"""查詢用的檢視資料（清單、儀表板、歷史紀錄），供 Bot 與網頁共用。"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from cyclekeep.core import calculator as calc
from cyclekeep.core.cycle_service import rate_points
from cyclekeep.core.item_service import get_item
from cyclekeep.db.models import Cycle, CycleStatus, Item


@dataclass(frozen=True)
class CycleView:
    id: int
    location: str
    size_multiplier: float
    start_at: datetime
    estimate: calc.Estimate
    due_soon: bool  # 已進入提前提醒範圍
    overdue: bool  # 已到預計用完時間

    @property
    def overdue_days(self) -> float:
        r = self.estimate.remaining_days
        return -r if r is not None and r < 0 else 0.0


@dataclass(frozen=True)
class ItemView:
    id: int
    name: str
    default_daily_rate: float
    lead_time_days: int
    stock_qty: int
    safety_stock: int
    initial_est_uses: float | None
    is_archived: bool
    baseline: calc.Baseline | None
    cycles: list[CycleView]
    purchase: calc.PurchaseCheck

    @property
    def initial_est_days(self) -> float | None:
        if self.initial_est_uses is None:
            return None
        return self.initial_est_uses / self.default_daily_rate


@dataclass(frozen=True)
class HistoryView:
    id: int
    location: str
    size_multiplier: float
    start_at: datetime
    end_at: datetime
    days: float
    total_actual_uses: float
    normalized_uses: float
    excluded: bool


def _cycle_view(item: Item, baseline: calc.Baseline | None, cycle: Cycle, now: datetime) -> CycleView:
    est = calc.estimate(baseline, cycle.size_multiplier, rate_points(cycle), cycle.start_at, now)
    return CycleView(
        id=cycle.id,
        location=cycle.location,
        size_multiplier=cycle.size_multiplier,
        start_at=cycle.start_at,
        estimate=est,
        due_soon=calc.is_due_soon(est.remaining_days, item.lead_time_days),
        overdue=calc.is_overdue(est.est_end_at, now),
    )


def _item_view(item: Item, active: list[Cycle], now: datetime) -> ItemView:
    baseline = calc.select_baseline(item.avg_normalized_uses, item.initial_est_uses)
    cycles = [_cycle_view(item, baseline, c, now) for c in sorted(active, key=lambda c: c.start_at)]
    purchase = calc.purchase_check(
        item.stock_qty, item.safety_stock, [c.estimate.remaining_days for c in cycles], item.lead_time_days
    )
    return ItemView(
        id=item.id,
        name=item.name,
        default_daily_rate=item.default_daily_rate,
        lead_time_days=item.lead_time_days,
        stock_qty=item.stock_qty,
        safety_stock=item.safety_stock,
        initial_est_uses=item.initial_est_uses,
        is_archived=item.is_archived,
        baseline=baseline,
        cycles=cycles,
        purchase=purchase,
    )


async def _active_cycles(session: AsyncSession, item_ids: list[int]) -> dict[int, list[Cycle]]:
    result: dict[int, list[Cycle]] = {i: [] for i in item_ids}
    if not item_ids:
        return result
    stmt = (
        select(Cycle)
        .where(Cycle.item_id.in_(item_ids), Cycle.status == CycleStatus.ACTIVE)
        .options(selectinload(Cycle.rate_logs))
        .execution_options(populate_existing=True)
    )
    for cycle in (await session.execute(stmt)).scalars():
        result[cycle.item_id].append(cycle)
    return result


async def build_overview(
    session: AsyncSession, owner_id: int, *, include_archived: bool = False, now: datetime | None = None
) -> list[ItemView]:
    now = now or datetime.now(UTC)
    stmt = select(Item).where(Item.owner_id == owner_id).order_by(Item.name).execution_options(populate_existing=True)
    if not include_archived:
        stmt = stmt.where(Item.is_archived.is_(False))
    items = list((await session.execute(stmt)).scalars())
    active = await _active_cycles(session, [i.id for i in items])
    return [_item_view(item, active[item.id], now) for item in items]


async def item_view(session: AsyncSession, owner_id: int, item_id: int, now: datetime | None = None) -> ItemView:
    item = await get_item(session, owner_id, item_id)
    await session.refresh(item)
    active = await _active_cycles(session, [item.id])
    return _item_view(item, active[item.id], now or datetime.now(UTC))


async def item_history(session: AsyncSession, owner_id: int, item_id: int) -> list[HistoryView]:
    """已結算週期，由新到舊。"""
    item = await get_item(session, owner_id, item_id)
    stmt = (
        select(Cycle)
        .where(Cycle.item_id == item.id, Cycle.status == CycleStatus.COMPLETED)
        .order_by(Cycle.end_at.desc())
        .execution_options(populate_existing=True)
    )
    views = []
    for c in (await session.execute(stmt)).scalars():
        total = c.total_actual_uses or 0.0
        views.append(
            HistoryView(
                id=c.id,
                location=c.location,
                size_multiplier=c.size_multiplier,
                start_at=c.start_at,
                end_at=c.end_at,
                days=calc.days_between(c.start_at, c.end_at),
                total_actual_uses=total,
                normalized_uses=calc.normalized_uses(total, c.size_multiplier),
                excluded=c.exclude_from_stats,
            )
        )
    return views
