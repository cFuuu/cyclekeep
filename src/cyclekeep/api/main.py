"""FastAPI 應用：把 Core Service 包成 JSON API，並提供靜態網頁。"""

from collections.abc import AsyncIterator
from datetime import date, datetime, time
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cyclekeep import __version__
from cyclekeep.config import Settings
from cyclekeep.core import actions, calculator, cycle_service, item_service, overview
from cyclekeep.core.errors import ConflictError, DomainError, InvalidInputError, NotFoundError

STATIC_DIR = Path(__file__).parent / "static"


# ---------- 請求資料 ----------


class ItemCreate(BaseModel):
    name: str
    default_daily_rate: float = Field(gt=0)
    lead_time_days: int = Field(default=3, ge=0)
    stock_qty: int = Field(default=0, ge=0)
    safety_stock: int = Field(default=0, ge=0)
    est_days: float | None = Field(default=None, gt=0)


class ItemUpdate(BaseModel):
    name: str | None = None
    default_daily_rate: float | None = Field(default=None, gt=0)
    lead_time_days: int | None = Field(default=None, ge=0)
    safety_stock: int | None = Field(default=None, ge=0)
    # 送出 null 代表清除初始預估；不送則不變
    est_days: float | None = Field(default=None, gt=0)


class ArchiveBody(BaseModel):
    archived: bool


class QtyBody(BaseModel):
    qty: int


class CycleOpen(BaseModel):
    item_id: int
    location: str | None = None
    size_multiplier: float = Field(default=1.0, gt=0)
    # 選填：開瓶日期（使用者時區），方便補記或測試；不填為現在
    start_date: date | None = None


class RateBody(BaseModel):
    daily_rate: float | None = Field(default=None, ge=0)
    weekly: float | None = Field(default=None, ge=0)
    note: str | None = None


class CompleteBody(BaseModel):
    exclude: bool = False
    open_new: bool = False
    new_multiplier: float = Field(default=1.0, gt=0)


class UndoBody(BaseModel):
    action_id: int | None = None


# ---------- 回應轉換 ----------


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def _cycle_json(c: overview.CycleView) -> dict:
    e = c.estimate
    return {
        "id": c.id,
        "location": c.location,
        "size_multiplier": c.size_multiplier,
        "start_at": c.start_at.isoformat(),
        "current_rate": e.current_rate,
        "used_uses": _round(e.used_uses, 1),
        "target_uses": _round(e.target_uses, 1),
        "remaining_days": _round(e.remaining_days, 1),
        "est_end_at": e.est_end_at.isoformat() if e.est_end_at else None,
        "progress": _round(e.progress, 4),
        "paused": e.paused,
        "has_prediction": e.has_prediction,
        "due_soon": c.due_soon,
        "overdue": c.overdue,
        "overdue_days": _round(c.overdue_days, 1),
    }


def _item_json(v: overview.ItemView) -> dict:
    return {
        "id": v.id,
        "name": v.name,
        "default_daily_rate": v.default_daily_rate,
        "lead_time_days": v.lead_time_days,
        "stock_qty": v.stock_qty,
        "safety_stock": v.safety_stock,
        "initial_est_days": _round(v.initial_est_days, 1),
        "is_archived": v.is_archived,
        "baseline_uses": _round(v.baseline.uses, 1) if v.baseline else None,
        "baseline_source": v.baseline.source.value if v.baseline else None,
        "due_soon_count": v.purchase.due_soon_count,
        "needs_purchase": v.purchase.needs_purchase,
        "cycles": [_cycle_json(c) for c in v.cycles],
    }


def _history_json(h: overview.HistoryView) -> dict:
    return {
        "id": h.id,
        "location": h.location,
        "size_multiplier": h.size_multiplier,
        "start_at": h.start_at.isoformat(),
        "end_at": h.end_at.isoformat(),
        "days": _round(h.days, 1),
        "total_actual_uses": _round(h.total_actual_uses, 1),
        "normalized_uses": _round(h.normalized_uses, 1),
        "excluded": h.excluded,
    }


def _undo_json(p: actions.UndoPreview | None) -> dict | None:
    if p is None:
        return None
    return {"action_id": p.action_id, "action": p.action.value, "summary": p.summary, "created_at": p.created_at.isoformat()}


# ---------- 應用程式 ----------


def create_app(settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]) -> FastAPI:
    app = FastAPI(title="CycleKeep", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json")
    owner_id = settings.owner_id
    tz = ZoneInfo(settings.timezone)

    async def get_session() -> AsyncIterator[AsyncSession]:
        # 每個請求一個交易：成功才 commit，發生例外則 rollback
        async with sessionmaker() as session, session.begin():
            yield session

    Session = Annotated[AsyncSession, Depends(get_session)]

    @app.exception_handler(DomainError)
    async def _domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        status = {NotFoundError: 404, ConflictError: 409, InvalidInputError: 422}.get(type(exc), 400)
        return JSONResponse({"detail": exc.message}, status_code=status)

    async def _item_detail(session: AsyncSession, item_id: int) -> dict:
        data = _item_json(await overview.item_view(session, owner_id, item_id))
        data["history"] = [_history_json(h) for h in await overview.item_history(session, owner_id, item_id)]
        return data

    @app.get("/api/meta")
    async def meta() -> dict:
        return {"version": __version__, "timezone": settings.timezone}

    @app.get("/api/dashboard")
    async def dashboard(session: Session, include_archived: bool = False) -> dict:
        views = await overview.build_overview(session, owner_id, include_archived=include_archived)
        return {
            "items": [_item_json(v) for v in views],
            "undo": _undo_json(await actions.peek_undo(session, owner_id)),
        }

    @app.get("/api/locations")
    async def locations(session: Session) -> list[str]:
        return await item_service.known_locations(session, owner_id)

    @app.post("/api/items", status_code=201)
    async def create_item(body: ItemCreate, session: Session) -> dict:
        item = await item_service.create_item(session, owner_id, **body.model_dump())
        return await _item_detail(session, item.id)

    @app.get("/api/items/{item_id}")
    async def get_item(item_id: int, session: Session) -> dict:
        return await _item_detail(session, item_id)

    @app.patch("/api/items/{item_id}")
    async def update_item(item_id: int, body: ItemUpdate, session: Session) -> dict:
        fields = body.model_dump(exclude_unset=True)
        await item_service.update_item(session, owner_id, item_id, **fields)
        return await _item_detail(session, item_id)

    @app.post("/api/items/{item_id}/archive")
    async def archive_item(item_id: int, body: ArchiveBody, session: Session) -> dict:
        await item_service.set_archived(session, owner_id, item_id, body.archived)
        return await _item_detail(session, item_id)

    @app.post("/api/items/{item_id}/restock")
    async def restock(item_id: int, body: QtyBody, session: Session) -> dict:
        await item_service.restock(session, owner_id, item_id, body.qty)
        return await _item_detail(session, item_id)

    @app.post("/api/items/{item_id}/stock")
    async def adjust_stock(item_id: int, body: QtyBody, session: Session) -> dict:
        await item_service.adjust_stock(session, owner_id, item_id, body.qty)
        return await _item_detail(session, item_id)

    @app.post("/api/cycles", status_code=201)
    async def open_cycle(body: CycleOpen, session: Session) -> dict:
        start_at = None
        if body.start_date is not None:
            # 以使用者時區當天 00:00 作為開瓶時間；今天則用現在
            if body.start_date < datetime.now(tz).date():
                start_at = datetime.combine(body.start_date, time(0, 0), tzinfo=tz)
            elif body.start_date > datetime.now(tz).date():
                raise InvalidInputError("開封日期不可晚於今天")
        await cycle_service.open_cycle(
            session,
            owner_id,
            body.item_id,
            location=body.location,
            size_multiplier=body.size_multiplier,
            start_at=start_at,
        )
        return await _item_detail(session, body.item_id)

    @app.post("/api/cycles/{cycle_id}/rate")
    async def change_rate(cycle_id: int, body: RateBody, session: Session) -> dict:
        if (body.daily_rate is None) == (body.weekly is None):
            raise InvalidInputError("請擇一填寫每日或每週次數")
        rate = body.daily_rate if body.daily_rate is not None else calculator.weekly_to_daily(body.weekly)
        cycle = await cycle_service.change_rate(session, owner_id, cycle_id, rate, note=body.note)
        return await _item_detail(session, cycle.item_id)

    @app.post("/api/cycles/{cycle_id}/complete")
    async def complete_cycle(cycle_id: int, body: CompleteBody, session: Session) -> dict:
        result = await cycle_service.complete_cycle(
            session,
            owner_id,
            cycle_id,
            exclude=body.exclude,
            open_new=body.open_new,
            new_multiplier=body.new_multiplier,
            avg_window=settings.avg_window,
        )
        return await _item_detail(session, result.cycle.item_id)

    @app.post("/api/undo")
    async def undo(body: UndoBody, session: Session) -> dict:
        done = await actions.undo(session, owner_id, body.action_id)
        return {"undone": _undo_json(done), "next": _undo_json(await actions.peek_undo(session, owner_id))}

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
