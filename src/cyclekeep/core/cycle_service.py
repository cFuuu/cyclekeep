"""開瓶、頻率變更、結算（規劃書 3.1、3.4）。

所有函式只 flush 不 commit，交易邊界由介面層負責。
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from cyclekeep.core import calculator as calc
from cyclekeep.core.actions import ActionRecorder
from cyclekeep.core.errors import ConflictError, InvalidInputError, NotFoundError
from cyclekeep.core.item_service import get_item
from cyclekeep.db.models import (
    ActionType,
    Cycle,
    CycleStatus,
    Item,
    StockLog,
    StockReason,
    UsageRateLog,
)

DEFAULT_LOCATION = "預設地點"
MAX_LOCATION_LENGTH = 50
# 容許使用者裝置與伺服器的時間誤差
CLOCK_SKEW = timedelta(minutes=5)


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def rate_points(cycle: Cycle) -> list[calc.RatePoint]:
    return [calc.RatePoint(log.daily_rate, log.effective_at) for log in cycle.rate_logs]


def _clean_location(location: str | None) -> str:
    location = (location or "").strip() or DEFAULT_LOCATION
    if len(location) > MAX_LOCATION_LENGTH:
        raise InvalidInputError(f"地點名稱不可超過 {MAX_LOCATION_LENGTH} 字")
    return location


def _check_multiplier(value: float) -> float:
    if value <= 0:
        raise InvalidInputError("容量倍率必須大於 0")
    return float(value)


def _check_rate(value: float) -> float:
    if value < 0:
        raise InvalidInputError("每日使用次數不可為負數（0 代表暫停）")
    return float(value)


def _last_nonzero_rate(cycle: Cycle) -> float | None:
    for log in reversed(cycle.rate_logs):
        if log.daily_rate > 0:
            return log.daily_rate
    return None


async def get_cycle(session: AsyncSession, owner_id: int, cycle_id: int) -> Cycle:
    stmt = (
        select(Cycle)
        .join(Item)
        .where(Cycle.id == cycle_id, Item.owner_id == owner_id)
        .options(selectinload(Cycle.rate_logs), selectinload(Cycle.item))
        .execution_options(populate_existing=True)
    )
    cycle = (await session.execute(stmt)).scalar_one_or_none()
    if cycle is None:
        raise NotFoundError("找不到這個使用週期")
    return cycle


async def _active_at(session: AsyncSession, item_id: int, location: str) -> Cycle | None:
    stmt = select(Cycle).where(
        Cycle.item_id == item_id, Cycle.location == location, Cycle.status == CycleStatus.ACTIVE
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _previous_rate(session: AsyncSession, item: Item, location: str) -> float:
    """新週期的初始每日次數：同地點上一輪最後的（非暫停）次數，否則用品項預設值。"""
    stmt = (
        select(Cycle)
        .where(Cycle.item_id == item.id, Cycle.location == location, Cycle.status == CycleStatus.COMPLETED)
        .order_by(Cycle.end_at.desc())
        .limit(1)
        .options(selectinload(Cycle.rate_logs))
    )
    prev = (await session.execute(stmt)).scalar_one_or_none()
    if prev is not None:
        rate = _last_nonzero_rate(prev)
        if rate is not None:
            return rate
    return item.default_daily_rate


async def _open(
    session: AsyncSession,
    rec: ActionRecorder,
    item: Item,
    *,
    location: str,
    size_multiplier: float,
    start_at: datetime,
    daily_rate: float | None,
) -> Cycle:
    if item.is_archived:
        raise ConflictError(f"「{item.name}」已停用，請先重新啟用")
    if await _active_at(session, item.id, location) is not None:
        raise ConflictError(f"「{item.name}」在「{location}」已有使用中的週期")

    rate = _check_rate(daily_rate) if daily_rate is not None else await _previous_rate(session, item, location)
    cycle = Cycle(
        item_id=item.id,
        location=location,
        size_multiplier=size_multiplier,
        start_at=start_at,
        status=CycleStatus.ACTIVE,
        rate_logs=[UsageRateLog(daily_rate=rate, effective_at=start_at, note="開瓶")],
    )
    rec.created(cycle)
    await session.flush()
    rec.created(cycle.rate_logs[0])

    # 有備品才扣 1；沒有備品也能開瓶（例如在外直接購買），庫存不會變負數
    if item.stock_qty > 0:
        rec.touch(item)
        item.stock_qty -= 1
        rec.created(StockLog(item_id=item.id, delta=-1, reason=StockReason.OPEN_CYCLE))
    return cycle


async def open_cycle(
    session: AsyncSession,
    owner_id: int,
    item_id: int,
    *,
    location: str | None = None,
    size_multiplier: float = 1.0,
    start_at: datetime | None = None,
    daily_rate: float | None = None,
    now: datetime | None = None,
) -> Cycle:
    now = _now(now)
    start_at = start_at or now
    if start_at > now + CLOCK_SKEW:
        raise InvalidInputError("開瓶時間不可晚於現在")
    item = await get_item(session, owner_id, item_id)
    location = _clean_location(location)
    rec = ActionRecorder(session)
    cycle = await _open(
        session,
        rec,
        item,
        location=location,
        size_multiplier=_check_multiplier(size_multiplier),
        start_at=start_at,
        daily_rate=daily_rate,
    )
    await rec.commit_action(
        owner_id, ActionType.OPEN_CYCLE, f"開瓶：{item.name}（{location}，{cycle.size_multiplier:g}x）"
    )
    return cycle


async def change_rate(
    session: AsyncSession,
    owner_id: int,
    cycle_id: int,
    daily_rate: float,
    *,
    note: str | None = None,
    now: datetime | None = None,
) -> Cycle:
    now = _now(now)
    rate = _check_rate(daily_rate)
    cycle = await get_cycle(session, owner_id, cycle_id)
    if cycle.status != CycleStatus.ACTIVE:
        raise ConflictError("此週期已結束，無法調整頻率")
    effective_at = max(now, cycle.start_at)
    rec = ActionRecorder(session)
    log = UsageRateLog(cycle_id=cycle.id, daily_rate=rate, effective_at=effective_at, note=note)
    cycle.rate_logs.append(log)
    rec.created(log)
    label = "暫停使用" if rate == 0 else f"每日 {rate:g} 次"
    await rec.commit_action(
        owner_id, ActionType.CHANGE_RATE, f"調整頻率為{label}：{cycle.item.name}（{cycle.location}）"
    )
    return cycle


async def recompute_average(session: AsyncSession, item: Item, window: int) -> float | None:
    """以最近 window 筆有效的已結算週期重算標準化平均。"""
    stmt = (
        select(Cycle)
        .where(Cycle.item_id == item.id, Cycle.status == CycleStatus.COMPLETED)
        .order_by(Cycle.end_at.desc())
    )
    history = [
        calc.HistoryEntry(calc.normalized_uses(c.total_actual_uses or 0, c.size_multiplier), c.exclude_from_stats)
        for c in (await session.execute(stmt)).scalars()
    ]
    item.avg_normalized_uses = calc.history_average(history, window)
    return item.avg_normalized_uses


@dataclass
class CompleteResult:
    cycle: Cycle
    new_cycle: Cycle | None


async def complete_cycle(
    session: AsyncSession,
    owner_id: int,
    cycle_id: int,
    *,
    end_at: datetime | None = None,
    exclude: bool = False,
    open_new: bool = False,
    new_multiplier: float = 1.0,
    avg_window: int = 5,
    now: datetime | None = None,
) -> CompleteResult:
    now = _now(now)
    end_at = end_at or now
    cycle = await get_cycle(session, owner_id, cycle_id)
    if cycle.status != CycleStatus.ACTIVE:
        raise ConflictError("此週期已經結算過了")
    if end_at < cycle.start_at:
        raise InvalidInputError("用完時間不可早於開瓶時間")
    if end_at > now + CLOCK_SKEW:
        raise InvalidInputError("用完時間不可晚於現在")
    if open_new:
        new_multiplier = _check_multiplier(new_multiplier)

    item = cycle.item
    rec = ActionRecorder(session)
    rec.touch(cycle)
    rec.touch(item)

    total = calc.actual_uses(rate_points(cycle), cycle.start_at, end_at)
    cycle.status = CycleStatus.COMPLETED
    cycle.end_at = end_at
    cycle.total_actual_uses = total
    # 整輪使用次數為 0（例如全程暫停）時自動排除，避免拉低平均
    cycle.exclude_from_stats = exclude or total <= 0
    await session.flush()
    await recompute_average(session, item, avg_window)

    new_cycle = None
    if open_new:
        new_cycle = await _open(
            session,
            rec,
            item,
            location=cycle.location,
            size_multiplier=new_multiplier,
            start_at=end_at,
            daily_rate=_last_nonzero_rate(cycle),
        )

    summary = f"用完：{item.name}（{cycle.location}）"
    if new_cycle is not None:
        summary += "，並開新瓶"
    await rec.commit_action(owner_id, ActionType.COMPLETE_CYCLE, summary)
    return CompleteResult(cycle, new_cycle)
