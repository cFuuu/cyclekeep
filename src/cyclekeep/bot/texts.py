"""Bot 訊息文字的排版與使用者輸入解析。"""

import html
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from cyclekeep.core.actions import UndoPreview
from cyclekeep.core.errors import InvalidInputError
from cyclekeep.core.overview import CycleView, ItemView


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def num(value: float, digits: int = 2) -> str:
    """去掉多餘的小數位，例如 2.0 → 2、1.50 → 1.5。"""
    return f"{round(value, digits):g}"


def fmt_date(dt: datetime, tz: ZoneInfo) -> str:
    local = dt.astimezone(tz)
    return f"{local.month}/{local.day}"


def fmt_datetime(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%Y/%m/%d %H:%M")


def cycle_status(c: CycleView, tz: ZoneInfo, now: datetime) -> str:
    """單一週期的狀態文字，與網頁介面的說法一致。"""
    e = c.estimate
    if not e.has_prediction:
        return f"計時中（已使用 {int((now - c.start_at).total_seconds() // 86400)} 天）"
    if e.paused:
        return "暫停中"
    if c.overdue:
        return f"已逾期 {max(1, round(c.overdue_days))} 天（原預計 {fmt_date(e.est_end_at, tz)}）"
    days = "少於 1 天" if e.remaining_days < 1 else f"剩餘 {round(e.remaining_days)} 天"
    text = f"{days}（預計 {fmt_date(e.est_end_at, tz)} 用罄）"
    return f"{text}・即將用罄" if c.due_soon else text


def cycle_label(c: CycleView) -> str:
    mult = f"，{num(c.size_multiplier)}x" if c.size_multiplier != 1 else ""
    return f"{c.location}{mult}"


def stock_text(v: ItemView) -> str:
    return f"庫存 {v.stock_qty}（安全庫存 {v.safety_stock}）"


def list_text(views: list[ItemView], tz: ZoneInfo, now: datetime) -> str:
    """/list 的清單內容。"""
    if not views:
        return "尚無品項。請先用 /add 新增正在使用的消耗品。"
    blocks = []
    for v in views:
        flag = "　⚠️ 待補貨" if v.purchase.needs_purchase else ""
        lines = [f"<b>{esc(v.name)}</b>　{stock_text(v)}{flag}"]
        if v.cycles:
            lines += [f"・{esc(cycle_label(c))}：{cycle_status(c, tz, now)}" for c in v.cycles]
        else:
            lines.append("・目前無開封使用中的項目")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n\n點選下方按鈕可操作單一項目。"


def cycle_text(v: ItemView, c: CycleView, tz: ZoneInfo, now: datetime) -> str:
    e = c.estimate
    usage = f"已使用約 {num(e.used_uses, 0)} 次"
    if e.target_uses is not None:
        usage += f"，預計每件 {num(e.target_uses, 0)} 次"
    rate = "暫停中" if e.paused else f"每日 {num(e.current_rate)} 次"
    return (
        f"<b>{esc(v.name)}（{esc(c.location)}）</b>\n"
        f"狀態：{cycle_status(c, tz, now)}\n"
        f"開封時間：{fmt_datetime(c.start_at, tz)}\n"
        f"容量倍率：{num(c.size_multiplier)}x\n"
        f"目前頻率：{rate}\n"
        f"用量：{usage}\n"
        f"{stock_text(v)}"
    )


def baseline_text(v: ItemView) -> str:
    if v.baseline is None:
        return "尚無資料，首件用罄後自動建立"
    if v.baseline.source.value == "HISTORY":
        return f"歷史平均每件約 {num(v.baseline.uses, 1)} 次"
    return f"依初始預估約 {num(v.initial_est_days, 1)} 天（{num(v.baseline.uses, 1)} 次）"


def item_text(v: ItemView, tz: ZoneInfo, now: datetime) -> str:
    est = f"{num(v.initial_est_days, 1)} 天" if v.initial_est_days is not None else "未設定"
    lines = [
        f"<b>{esc(v.name)}</b>" + ("（已停用）" if v.is_archived else ""),
        f"預設頻率：每日 {num(v.default_daily_rate)} 次",
        f"提前提醒天數：{v.lead_time_days} 天",
        stock_text(v),
        f"單件預估使用天數：{est}",
        f"預測基準：{baseline_text(v)}",
    ]
    if v.cycles:
        lines.append("使用中：")
        lines += [f"・{esc(cycle_label(c))}：{cycle_status(c, tz, now)}" for c in v.cycles]
    return "\n".join(lines)


def undo_text(p: UndoPreview, tz: ZoneInfo) -> str:
    return (
        f"即將復原：<b>{esc(p.summary)}</b>\n"
        f"操作時間：{fmt_datetime(p.created_at, tz)}\n"
        "可連續復原，每次復原一個步驟。"
    )


# ---------- 輸入解析 ----------

_WEEKLY = re.compile(r"^(?:每週|每周|w)\s*", re.IGNORECASE)
_DAILY = re.compile(r"^(?:每日|每天|d)\s*", re.IGNORECASE)


def parse_number(text: str | None, *, allow_zero: bool = True) -> float:
    try:
        value = float((text or "").strip())
    except ValueError:
        raise InvalidInputError("請輸入數字") from None
    if value < 0 or (value == 0 and not allow_zero) or value != value:
        raise InvalidInputError("數字必須大於 0" if not allow_zero else "數字不可為負數")
    return value


def parse_int(text: str | None, *, minimum: int = 0) -> int:
    value = parse_number(text)
    if value != int(value) or value < minimum:
        raise InvalidInputError(f"請輸入不小於 {minimum} 的整數")
    return int(value)


def parse_rate(text: str | None) -> tuple[float, bool]:
    """解析使用頻率，回傳 (數值, 是否為每週)；支援「每週 14」「w14」「每日 2」「2」。"""
    raw = (text or "").strip()
    weekly = bool(_WEEKLY.match(raw))
    raw = _DAILY.sub("", _WEEKLY.sub("", raw)).removesuffix("次").strip()
    return parse_number(raw), weekly
