from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from cyclekeep.core import actions, cycle_service, item_service, overview
from cyclekeep.core.errors import ConflictError, InvalidInputError, NotFoundError
from cyclekeep.db.models import ActionLog, Cycle, CycleStatus, Item, StockLog, UsageRateLog

OWNER = 1
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def day(n: float) -> datetime:
    return T0 + timedelta(days=n)


async def new_item(session, **kw):
    params = {"name": "洗手乳", "default_daily_rate": 3, "lead_time_days": 3, "stock_qty": 1}
    params.update(kw)
    return await item_service.create_item(session, OWNER, **params)


async def state(session) -> dict:
    """資料庫目前狀態的摘要，用來比對 undo 前後是否一致。"""
    session.expire_all()
    items = (await session.execute(select(Item).order_by(Item.id))).scalars().all()
    cycles = (await session.execute(select(Cycle).order_by(Cycle.id))).scalars().all()
    return {
        "items": [
            (i.id, i.name, i.stock_qty, i.safety_stock, i.default_daily_rate, i.avg_normalized_uses, i.is_archived)
            for i in items
        ],
        "cycles": [(c.id, c.location, c.status, c.end_at, c.total_actual_uses, c.exclude_from_stats) for c in cycles],
        "rate_logs": await session.scalar(select(func.count()).select_from(UsageRateLog)),
        "stock_logs": await session.scalar(select(func.count()).select_from(StockLog)),
    }


class TestItems:
    async def test_create_with_initial_estimate(self, session):
        item = await new_item(session, est_days=30)
        assert item.initial_est_uses == 90
        assert item.stock_qty == 1

    async def test_name_must_be_unique(self, session):
        await new_item(session)
        with pytest.raises(ConflictError):
            await new_item(session, name=" 洗手乳 ")

    @pytest.mark.parametrize(
        "kw",
        [{"name": "  "}, {"default_daily_rate": 0}, {"stock_qty": -1}, {"lead_time_days": -1}, {"est_days": 0}],
    )
    async def test_invalid_input(self, session, kw):
        with pytest.raises(InvalidInputError):
            await new_item(session, **kw)

    async def test_other_owner_cannot_access(self, session):
        item = await new_item(session)
        with pytest.raises(NotFoundError):
            await item_service.restock(session, 999, item.id)

    async def test_restock_and_adjust(self, session):
        item = await new_item(session)
        await item_service.restock(session, OWNER, item.id, 3)
        assert item.stock_qty == 4
        await item_service.adjust_stock(session, OWNER, item.id, 2)
        assert item.stock_qty == 2
        with pytest.raises(InvalidInputError):
            await item_service.adjust_stock(session, OWNER, item.id, 2)
        with pytest.raises(InvalidInputError):
            await item_service.adjust_stock(session, OWNER, item.id, -1)

    async def test_archive_blocked_while_active(self, session):
        item = await new_item(session)
        await cycle_service.open_cycle(session, OWNER, item.id, location="浴室", now=day(0))
        with pytest.raises(ConflictError):
            await item_service.set_archived(session, OWNER, item.id, True)

    async def test_archived_hidden_and_cannot_open(self, session):
        item = await new_item(session)
        await item_service.set_archived(session, OWNER, item.id, True)
        assert await item_service.list_items(session, OWNER) == []
        with pytest.raises(ConflictError):
            await cycle_service.open_cycle(session, OWNER, item.id, now=day(0))


class TestCycles:
    async def test_open_deducts_stock(self, session):
        item = await new_item(session, stock_qty=2)
        await cycle_service.open_cycle(session, OWNER, item.id, location="浴室", now=day(0))
        assert item.stock_qty == 1

    async def test_open_without_stock_never_negative(self, session):
        item = await new_item(session, stock_qty=0)
        await cycle_service.open_cycle(session, OWNER, item.id, now=day(0))
        assert item.stock_qty == 0

    async def test_one_active_per_location(self, session):
        item = await new_item(session, stock_qty=5)
        await cycle_service.open_cycle(session, OWNER, item.id, location="浴室", now=day(0))
        await cycle_service.open_cycle(session, OWNER, item.id, location="廚房", now=day(0))
        with pytest.raises(ConflictError):
            await cycle_service.open_cycle(session, OWNER, item.id, location="浴室", now=day(0))

    async def test_future_start_rejected(self, session):
        item = await new_item(session)
        with pytest.raises(InvalidInputError):
            await cycle_service.open_cycle(session, OWNER, item.id, start_at=day(2), now=day(0))

    async def test_complete_computes_average(self, session):
        item = await new_item(session)
        cycle = await cycle_service.open_cycle(session, OWNER, item.id, start_at=day(0), now=day(0))
        await cycle_service.change_rate(session, OWNER, cycle.id, 1, now=day(10))
        result = await cycle_service.complete_cycle(session, OWNER, cycle.id, now=day(20))
        # 10 天 × 3 次 + 10 天 × 1 次 = 40 次
        assert result.cycle.total_actual_uses == pytest.approx(40)
        assert item.avg_normalized_uses == pytest.approx(40)

    async def test_average_uses_size_multiplier(self, session):
        item = await new_item(session, stock_qty=0)
        cycle = await cycle_service.open_cycle(session, OWNER, item.id, size_multiplier=2.0, start_at=day(0), now=day(0))
        await cycle_service.complete_cycle(session, OWNER, cycle.id, now=day(20))
        # 60 次 / 2.0 = 30
        assert item.avg_normalized_uses == pytest.approx(30)

    async def test_excluded_cycle_not_in_average(self, session):
        item = await new_item(session, stock_qty=0, est_days=10)
        cycle = await cycle_service.open_cycle(session, OWNER, item.id, start_at=day(0), now=day(0))
        await cycle_service.complete_cycle(session, OWNER, cycle.id, exclude=True, now=day(5))
        assert item.avg_normalized_uses is None
        # 退回使用初始預估
        views = await overview.build_overview(session, OWNER, now=day(5))
        assert views[0].baseline.uses == 30

    async def test_zero_use_cycle_auto_excluded(self, session):
        item = await new_item(session, stock_qty=0)
        cycle = await cycle_service.open_cycle(session, OWNER, item.id, daily_rate=0, start_at=day(0), now=day(0))
        result = await cycle_service.complete_cycle(session, OWNER, cycle.id, now=day(5))
        assert result.cycle.exclude_from_stats
        assert item.avg_normalized_uses is None

    async def test_complete_and_open_new_inherits_location_and_rate(self, session):
        item = await new_item(session, stock_qty=1)
        cycle = await cycle_service.open_cycle(session, OWNER, item.id, location="浴室", start_at=day(0), now=day(0))
        await cycle_service.change_rate(session, OWNER, cycle.id, 2, now=day(1))
        result = await cycle_service.complete_cycle(session, OWNER, cycle.id, open_new=True, new_multiplier=2.0, now=day(10))
        new = await cycle_service.get_cycle(session, OWNER, result.new_cycle.id)
        assert new.location == "浴室"
        assert new.size_multiplier == 2.0
        assert new.start_at == day(10)
        assert new.rate_logs[0].daily_rate == 2

    async def test_new_cycle_uses_previous_rate_at_same_location(self, session):
        item = await new_item(session, stock_qty=0)
        c1 = await cycle_service.open_cycle(session, OWNER, item.id, location="浴室", start_at=day(0), now=day(0))
        await cycle_service.change_rate(session, OWNER, c1.id, 5, now=day(1))
        await cycle_service.complete_cycle(session, OWNER, c1.id, now=day(5))
        c2 = await cycle_service.open_cycle(session, OWNER, item.id, location="浴室", now=day(6))
        c3 = await cycle_service.open_cycle(session, OWNER, item.id, location="廚房", now=day(6))
        assert c2.rate_logs[0].daily_rate == 5
        assert c3.rate_logs[0].daily_rate == 3  # 新地點用品項預設值

    async def test_cannot_complete_twice(self, session):
        item = await new_item(session)
        cycle = await cycle_service.open_cycle(session, OWNER, item.id, start_at=day(0), now=day(0))
        await cycle_service.complete_cycle(session, OWNER, cycle.id, now=day(1))
        with pytest.raises(ConflictError):
            await cycle_service.complete_cycle(session, OWNER, cycle.id, now=day(2))
        with pytest.raises(ConflictError):
            await cycle_service.change_rate(session, OWNER, cycle.id, 1, now=day(2))

    async def test_known_locations_most_recent_first(self, session):
        item = await new_item(session, stock_qty=0)
        await cycle_service.open_cycle(session, OWNER, item.id, location="廚房", start_at=day(0), now=day(5))
        await cycle_service.open_cycle(session, OWNER, item.id, location="浴室", start_at=day(3), now=day(5))
        assert await item_service.known_locations(session, OWNER) == ["浴室", "廚房"]


class TestOverview:
    async def test_multi_location_purchase_reminder(self, session):
        item = await new_item(session, stock_qty=3, safety_stock=0, est_days=10)
        for loc in ("浴室", "廚房"):
            await cycle_service.open_cycle(session, OWNER, item.id, location=loc, start_at=day(0), now=day(0))
        # 備品剩 1，兩處在第 8 天都剩 2 天
        views = await overview.build_overview(session, OWNER, now=day(8))
        v = views[0]
        assert v.stock_qty == 1
        assert v.purchase.due_soon_count == 2
        assert v.purchase.needs_purchase
        assert all(c.due_soon for c in v.cycles)

    async def test_overdue_days(self, session):
        item = await new_item(session, stock_qty=0, est_days=10)
        await cycle_service.open_cycle(session, OWNER, item.id, start_at=day(0), now=day(0))
        v = (await overview.build_overview(session, OWNER, now=day(12)))[0]
        assert v.cycles[0].overdue
        assert v.cycles[0].overdue_days == pytest.approx(2)

    async def test_history(self, session):
        item = await new_item(session, stock_qty=0)
        cycle = await cycle_service.open_cycle(session, OWNER, item.id, size_multiplier=2.0, start_at=day(0), now=day(0))
        await cycle_service.complete_cycle(session, OWNER, cycle.id, now=day(10))
        history = await overview.item_history(session, OWNER, item.id)
        assert len(history) == 1
        assert history[0].days == pytest.approx(10)
        assert history[0].normalized_uses == pytest.approx(15)


class TestUndo:
    async def test_nothing_to_undo(self, session):
        assert await actions.peek_undo(session, OWNER) is None
        with pytest.raises(NotFoundError):
            await actions.undo(session, OWNER)

    async def test_undo_create_item(self, session):
        before = await state(session)
        await new_item(session)
        await actions.undo(session, OWNER)
        assert await state(session) == before

    async def test_undo_restock(self, session):
        item = await new_item(session)
        before = await state(session)
        await item_service.restock(session, OWNER, item.id, 5)
        await actions.undo(session, OWNER)
        assert await state(session) == before

    async def test_undo_open_restores_stock(self, session):
        item = await new_item(session, stock_qty=2)
        before = await state(session)
        await cycle_service.open_cycle(session, OWNER, item.id, location="浴室", now=day(0))
        await actions.undo(session, OWNER)
        assert await state(session) == before

    async def test_undo_complete_with_new_cycle(self, session):
        item = await new_item(session, stock_qty=2)
        cycle = await cycle_service.open_cycle(session, OWNER, item.id, location="浴室", start_at=day(0), now=day(0))
        before = await state(session)
        await cycle_service.complete_cycle(session, OWNER, cycle.id, open_new=True, now=day(10))
        await actions.undo(session, OWNER)
        after = await state(session)
        assert after == before
        assert after["cycles"][0][2] == CycleStatus.ACTIVE

    async def test_undo_change_rate(self, session):
        item = await new_item(session)
        cycle = await cycle_service.open_cycle(session, OWNER, item.id, now=day(0))
        before = await state(session)
        await cycle_service.change_rate(session, OWNER, cycle.id, 0, now=day(1))
        await actions.undo(session, OWNER)
        assert await state(session) == before

    async def test_undo_update_archive_adjust(self, session):
        item = await new_item(session)
        before = await state(session)
        await item_service.update_item(session, OWNER, item.id, name="洗碗精", safety_stock=2)
        await item_service.set_archived(session, OWNER, item.id, True)
        await item_service.adjust_stock(session, OWNER, item.id, 7)
        for _ in range(3):
            await actions.undo(session, OWNER)
        assert await state(session) == before

    async def test_multi_step_undo_in_reverse_order(self, session):
        item = await new_item(session, stock_qty=0)
        await item_service.restock(session, OWNER, item.id, 1)
        await item_service.restock(session, OWNER, item.id, 2)
        preview = await actions.peek_undo(session, OWNER)
        assert "+2" in preview.summary
        await actions.undo(session, OWNER, preview.action_id)
        assert "+1" in (await actions.peek_undo(session, OWNER)).summary

    async def test_undo_requires_latest_action(self, session):
        item = await new_item(session)
        stale = await actions.peek_undo(session, OWNER)
        await item_service.restock(session, OWNER, item.id, 1)
        with pytest.raises(NotFoundError):
            await actions.undo(session, OWNER, stale.action_id)

    async def test_undo_only_own_actions(self, session):
        await new_item(session)
        with pytest.raises(NotFoundError):
            await actions.undo(session, 999)
        assert await session.scalar(select(func.count()).select_from(ActionLog).where(ActionLog.undone.is_(False))) == 1
