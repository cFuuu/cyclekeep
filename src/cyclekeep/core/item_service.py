"""品項與備品庫存操作。

所有函式只 flush 不 commit，交易邊界由介面層（Bot / API）負責。
"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cyclekeep.core.actions import ActionRecorder
from cyclekeep.core.errors import ConflictError, InvalidInputError, NotFoundError
from cyclekeep.db.models import ActionType, Cycle, CycleStatus, Item, StockLog, StockReason

# 用於 update_item 區分「未提供」與「明確設為 None」
UNSET: object = object()

MAX_NAME_LENGTH = 100


def _clean_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise InvalidInputError("品項名稱不可空白")
    if len(name) > MAX_NAME_LENGTH:
        raise InvalidInputError(f"品項名稱不可超過 {MAX_NAME_LENGTH} 字")
    return name


def _check_rate(rate: float) -> float:
    if rate <= 0:
        raise InvalidInputError("預設每日使用次數必須大於 0")
    return float(rate)


def _check_non_negative(value: int, label: str) -> int:
    if value < 0:
        raise InvalidInputError(f"{label}不可為負數")
    return int(value)


def _est_uses(est_days: float | None, rate: float) -> float | None:
    if est_days is None:
        return None
    if est_days <= 0:
        raise InvalidInputError("預估天數必須大於 0")
    return est_days * rate


async def _ensure_unique_name(session: AsyncSession, owner_id: int, name: str, exclude_id: int | None = None) -> None:
    stmt = select(Item.id).where(Item.owner_id == owner_id, Item.name == name)
    if exclude_id is not None:
        stmt = stmt.where(Item.id != exclude_id)
    if (await session.execute(stmt)).first() is not None:
        raise ConflictError(f"已有名為「{name}」的品項")


async def get_item(session: AsyncSession, owner_id: int, item_id: int) -> Item:
    item = await session.get(Item, item_id)
    if item is None or item.owner_id != owner_id:
        raise NotFoundError("找不到這個品項")
    return item


async def list_items(session: AsyncSession, owner_id: int, include_archived: bool = False) -> list[Item]:
    stmt = select(Item).where(Item.owner_id == owner_id).order_by(Item.name)
    if not include_archived:
        stmt = stmt.where(Item.is_archived.is_(False))
    return list((await session.execute(stmt)).scalars())


async def create_item(
    session: AsyncSession,
    owner_id: int,
    *,
    name: str,
    default_daily_rate: float,
    lead_time_days: int = 3,
    stock_qty: int = 0,
    safety_stock: int = 0,
    est_days: float | None = None,
) -> Item:
    name = _clean_name(name)
    rate = _check_rate(default_daily_rate)
    await _ensure_unique_name(session, owner_id, name)

    rec = ActionRecorder(session)
    item = Item(
        owner_id=owner_id,
        name=name,
        default_daily_rate=rate,
        lead_time_days=_check_non_negative(lead_time_days, "提前提醒天數"),
        stock_qty=_check_non_negative(stock_qty, "初始庫存數"),
        safety_stock=_check_non_negative(safety_stock, "安全庫存"),
        initial_est_uses=_est_uses(est_days, rate),
    )
    rec.created(item)
    await session.flush()
    if item.stock_qty > 0:
        rec.created(StockLog(item_id=item.id, delta=item.stock_qty, reason=StockReason.ADJUSTMENT))
    await rec.commit_action(owner_id, ActionType.CREATE_ITEM, f"新增品項：{name}")
    return item


async def update_item(
    session: AsyncSession,
    owner_id: int,
    item_id: int,
    *,
    name: str | None = None,
    default_daily_rate: float | None = None,
    lead_time_days: int | None = None,
    safety_stock: int | None = None,
    est_days: float | None | object = UNSET,
) -> Item:
    """修改品項參數；est_days 傳 None 代表清除初始預估。"""
    item = await get_item(session, owner_id, item_id)
    rec = ActionRecorder(session)
    rec.touch(item)

    if name is not None:
        name = _clean_name(name)
        await _ensure_unique_name(session, owner_id, name, exclude_id=item.id)
        item.name = name
    if default_daily_rate is not None:
        item.default_daily_rate = _check_rate(default_daily_rate)
    if lead_time_days is not None:
        item.lead_time_days = _check_non_negative(lead_time_days, "提前提醒天數")
    if safety_stock is not None:
        item.safety_stock = _check_non_negative(safety_stock, "安全庫存")
    if est_days is not UNSET:
        item.initial_est_uses = _est_uses(est_days, item.default_daily_rate)  # type: ignore[arg-type]

    await rec.commit_action(owner_id, ActionType.UPDATE_ITEM, f"修改品項：{item.name}")
    return item


async def set_archived(session: AsyncSession, owner_id: int, item_id: int, archived: bool) -> Item:
    item = await get_item(session, owner_id, item_id)
    if item.is_archived == archived:
        return item
    if archived:
        active = await session.scalar(
            select(func.count()).select_from(Cycle).where(Cycle.item_id == item.id, Cycle.status == CycleStatus.ACTIVE)
        )
        if active:
            raise ConflictError("此品項還有使用中的週期，請先結束後再停用")
    rec = ActionRecorder(session)
    rec.touch(item)
    item.is_archived = archived
    label = "停用" if archived else "重新啟用"
    await rec.commit_action(owner_id, ActionType.ARCHIVE_ITEM, f"{label}品項：{item.name}")
    return item


async def restock(session: AsyncSession, owner_id: int, item_id: int, qty: int = 1) -> Item:
    if qty < 1:
        raise InvalidInputError("補貨數量至少為 1")
    item = await get_item(session, owner_id, item_id)
    rec = ActionRecorder(session)
    rec.touch(item)
    item.stock_qty += qty
    rec.created(StockLog(item_id=item.id, delta=qty, reason=StockReason.PURCHASE))
    await rec.commit_action(owner_id, ActionType.RESTOCK, f"補貨 +{qty}：{item.name}")
    return item


async def adjust_stock(session: AsyncSession, owner_id: int, item_id: int, new_qty: int) -> Item:
    """盤點：直接設定目前備品數量。"""
    new_qty = _check_non_negative(new_qty, "庫存數量")
    item = await get_item(session, owner_id, item_id)
    delta = new_qty - item.stock_qty
    if delta == 0:
        raise InvalidInputError("庫存數量沒有變化")
    rec = ActionRecorder(session)
    rec.touch(item)
    item.stock_qty = new_qty
    rec.created(StockLog(item_id=item.id, delta=delta, reason=StockReason.ADJUSTMENT))
    await rec.commit_action(owner_id, ActionType.ADJUST_STOCK, f"盤點庫存為 {new_qty}：{item.name}")
    return item


async def known_locations(session: AsyncSession, owner_id: int) -> list[str]:
    """使用者曾用過的地點，最近使用的排前面。"""
    stmt = (
        select(Cycle.location, func.max(Cycle.start_at).label("last"))
        .join(Item, Item.id == Cycle.item_id)
        .where(Item.owner_id == owner_id)
        .group_by(Cycle.location)
        .order_by(func.max(Cycle.start_at).desc())
    )
    return [row.location for row in await session.execute(stmt)]
