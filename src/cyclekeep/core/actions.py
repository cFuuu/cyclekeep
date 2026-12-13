"""操作紀錄與復原（規劃書 3.5）。

每個會修改資料的操作都透過 ActionRecorder 記錄：
- touch(obj)：修改前先保存該資料列快照
- created(obj)：記錄新建立的資料列
復原時刪除新建立的資料列（由新到舊），再把快照寫回。
"""

from dataclasses import dataclass
from datetime import date, datetime, time
from enum import Enum

from sqlalchemy import Enum as SAEnum
from sqlalchemy import Time, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from cyclekeep.core.errors import NotFoundError
from cyclekeep.db.models import ActionLog, ActionType, Base
from cyclekeep.db.types import UTCDateTime


def _model_by_table(table: str) -> type[Base]:
    for mapper in Base.registry.mappers:
        if mapper.local_table.name == table:
            return mapper.class_
    raise KeyError(table)


def _dump(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    return value


def _load(column_type: object, value: object) -> object:
    if value is None:
        return None
    if isinstance(column_type, UTCDateTime):
        return datetime.fromisoformat(value)
    if isinstance(column_type, Time):
        return time.fromisoformat(value)
    if isinstance(column_type, SAEnum) and column_type.enum_class is not None:
        return column_type.enum_class(value)
    return value


def _snapshot(obj: Base) -> dict[str, object]:
    mapper = inspect(obj).mapper
    return {attr.key: _dump(getattr(obj, attr.key)) for attr in mapper.column_attrs}


class ActionRecorder:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self._snapshots: dict[tuple[str, int], dict[str, object]] = {}
        self._created: list[Base] = []

    def touch(self, obj: Base) -> None:
        """在修改 obj 之前呼叫；同一資料列只保存第一次的狀態。"""
        key = (obj.__tablename__, obj.id)
        if key not in self._snapshots:
            self._snapshots[key] = _snapshot(obj)

    def created(self, obj: Base) -> None:
        self.session.add(obj)
        self._created.append(obj)

    async def commit_action(self, owner_id: int, action: ActionType, summary: str) -> ActionLog:
        await self.session.flush()  # 取得新資料列的 id
        payload = {
            "created": [[obj.__tablename__, obj.id] for obj in self._created],
            "snapshots": [[table, pk, data] for (table, pk), data in self._snapshots.items()],
        }
        log = ActionLog(owner_id=owner_id, action=action, summary=summary[:200], payload=payload)
        self.session.add(log)
        await self.session.flush()
        return log


@dataclass(frozen=True)
class UndoPreview:
    action_id: int
    action: ActionType
    summary: str
    created_at: datetime


async def _latest(session: AsyncSession, owner_id: int) -> ActionLog | None:
    stmt = (
        select(ActionLog)
        .where(ActionLog.owner_id == owner_id, ActionLog.undone.is_(False))
        .order_by(ActionLog.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def peek_undo(session: AsyncSession, owner_id: int) -> UndoPreview | None:
    """查看下一個可復原的操作（不執行）。"""
    log = await _latest(session, owner_id)
    if log is None:
        return None
    return UndoPreview(log.id, log.action, log.summary, log.created_at)


async def undo(session: AsyncSession, owner_id: int, action_id: int | None = None) -> UndoPreview:
    """復原最近一次操作。

    action_id 用於確認：顯示預覽後若期間又有新操作，拒絕執行以免復原錯誤的操作。
    """
    log = await _latest(session, owner_id)
    if log is None:
        raise NotFoundError("沒有可以復原的操作")
    if action_id is not None and log.id != action_id:
        raise NotFoundError("要復原的操作已不是最新一筆，請重新確認")

    # 先刪除新建立的資料列（由新到舊，避免外鍵與唯一約束衝突）
    for table, pk in reversed(log.payload["created"]):
        obj = await session.get(_model_by_table(table), pk)
        if obj is not None:
            await session.delete(obj)
            await session.flush()

    # 再把修改前的快照寫回
    for table, pk, data in log.payload["snapshots"]:
        model = _model_by_table(table)
        obj = await session.get(model, pk)
        if obj is None:
            continue
        columns = inspect(model).columns
        for key, value in data.items():
            setattr(obj, key, _load(columns[key].type, value))
    await session.flush()

    log.undone = True
    await session.flush()
    preview = UndoPreview(log.id, log.action, log.summary, log.created_at)
    # 清除快取，避免之後讀到復原前的關聯資料（呼叫端需重新查詢）
    session.expire_all()
    return preview
