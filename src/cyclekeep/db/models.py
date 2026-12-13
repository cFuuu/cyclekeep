"""SQLAlchemy 資料表定義（對應規劃書第 4 節）。"""

import enum
from datetime import UTC, datetime, time

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from cyclekeep.db.types import UTCDateTime


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Scope(enum.StrEnum):
    PERSONAL = "PERSONAL"
    SHARED = "SHARED"


class CycleStatus(enum.StrEnum):
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"


class StockReason(enum.StrEnum):
    PURCHASE = "PURCHASE"
    OPEN_CYCLE = "OPEN_CYCLE"
    ADJUSTMENT = "ADJUSTMENT"


class NotifyMode(enum.StrEnum):
    DIGEST = "DIGEST"
    INDIVIDUAL = "INDIVIDUAL"


class ActionType(enum.StrEnum):
    CREATE_ITEM = "CREATE_ITEM"
    UPDATE_ITEM = "UPDATE_ITEM"
    ARCHIVE_ITEM = "ARCHIVE_ITEM"
    OPEN_CYCLE = "OPEN_CYCLE"
    COMPLETE_CYCLE = "COMPLETE_CYCLE"
    RESTOCK = "RESTOCK"
    ADJUST_STOCK = "ADJUST_STOCK"
    CHANGE_RATE = "CHANGE_RATE"


def _enum(cls: type[enum.Enum]) -> Enum:
    # 以字串儲存（不使用資料庫原生 enum），方便 SQLite / PostgreSQL 互換
    return Enum(cls, native_enum=False, length=32)


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("owner_id", "name", name="uq_items_owner_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, index=True)
    name: Mapped[str] = mapped_column(String(100))
    default_daily_rate: Mapped[float] = mapped_column(Float)
    lead_time_days: Mapped[int] = mapped_column(Integer, default=3)
    stock_qty: Mapped[int] = mapped_column(Integer, default=0)
    safety_stock: Mapped[int] = mapped_column(Integer, default=0)
    initial_est_uses: Mapped[float | None] = mapped_column(Float)
    avg_normalized_uses: Mapped[float | None] = mapped_column(Float)
    scope: Mapped[Scope] = mapped_column(_enum(Scope), default=Scope.PERSONAL)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    purchase_reminded_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    purchase_snooze_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    # passive_deletes：刪除品項時交由資料庫 ON DELETE CASCADE 處理
    cycles: Mapped[list["Cycle"]] = relationship(back_populates="item", passive_deletes=True)


class Cycle(Base):
    __tablename__ = "cycles"
    __table_args__ = (
        # 同品項同地點同時最多一個 ACTIVE 週期
        Index(
            "uq_cycles_active_item_location",
            "item_id",
            "location",
            unique=True,
            sqlite_where=text("status = 'ACTIVE'"),
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), index=True)
    location: Mapped[str] = mapped_column(String(50), default="預設地點")
    size_multiplier: Mapped[float] = mapped_column(Float, default=1.0)
    start_at: Mapped[datetime] = mapped_column(UTCDateTime)
    end_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[CycleStatus] = mapped_column(_enum(CycleStatus), default=CycleStatus.ACTIVE)
    total_actual_uses: Mapped[float | None] = mapped_column(Float)
    exclude_from_stats: Mapped[bool] = mapped_column(Boolean, default=False)
    last_reminded_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    confirm_snooze_until: Mapped[datetime | None] = mapped_column(UTCDateTime)

    item: Mapped[Item] = relationship(back_populates="cycles")
    rate_logs: Mapped[list["UsageRateLog"]] = relationship(
        back_populates="cycle",
        order_by="UsageRateLog.effective_at",
        passive_deletes=True,
    )


class UsageRateLog(Base):
    __tablename__ = "usage_rate_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    cycle_id: Mapped[int] = mapped_column(ForeignKey("cycles.id", ondelete="CASCADE"), index=True)
    daily_rate: Mapped[float] = mapped_column(Float)
    effective_at: Mapped[datetime] = mapped_column(UTCDateTime)
    note: Mapped[str | None] = mapped_column(String(200))

    cycle: Mapped[Cycle] = relationship(back_populates="rate_logs")


class StockLog(Base):
    __tablename__ = "stock_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), index=True)
    delta: Mapped[int] = mapped_column(Integer)
    reason: Mapped[StockReason] = mapped_column(_enum(StockReason))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class UserSettings(Base):
    __tablename__ = "user_settings"

    telegram_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    notify_time: Mapped[time] = mapped_column(Time, default=time(21, 0))
    notify_mode: Mapped[NotifyMode] = mapped_column(_enum(NotifyMode), default=NotifyMode.DIGEST)
    repeat_interval_days: Mapped[int] = mapped_column(Integer, default=1)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Taipei")


class ActionLog(Base):
    __tablename__ = "action_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, index=True)
    action: Mapped[ActionType] = mapped_column(_enum(ActionType))
    # 顯示給使用者的說明，例如「開瓶：洗手乳（浴室）」
    summary: Mapped[str] = mapped_column(String(200))
    # 復原所需資料：變更前快照與新建立的資料列
    payload: Mapped[dict] = mapped_column(JSON)
    undone: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
