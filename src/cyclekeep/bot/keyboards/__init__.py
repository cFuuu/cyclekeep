"""Inline Keyboard 的回呼資料與排版。

callback_data 上限 64 bytes，因此只放 ID 與短代碼；地點等長字串存在 FSM 資料中，以索引引用。
"""

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from cyclekeep.core.actions import UndoPreview
from cyclekeep.core.overview import ItemView


class Menu(CallbackData, prefix="m"):
    action: str  # list / open / add / items / undo


class Cancel(CallbackData, prefix="x"):
    pass


class Quick(CallbackData, prefix="q"):
    """引導流程中的快捷值；帶上步驟名稱，過期的按鈕在其他步驟被點到時可以辨識。"""

    step: str
    value: str


class OpenPick(CallbackData, prefix="op"):
    item_id: int


class LocPick(CallbackData, prefix="lp"):
    index: int  # -1 代表預設地點


class MultPick(CallbackData, prefix="mp"):
    value: str  # "1"、"2" 或 "c"（自訂）


class CycleAct(CallbackData, prefix="cy"):
    cycle_id: int
    act: str  # show / done / done_new / done_only / rate / pause / r1 / rn


class ItemAct(CallbackData, prefix="it"):
    item_id: int
    act: str  # show / name / rate / lead / safety / est / stock / archive / unarchive / open


class UndoConfirm(CallbackData, prefix="un"):
    action_id: int


def _btn(text: str, data: CallbackData) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data.pack())


def cancel_row() -> list[InlineKeyboardButton]:
    return [_btn("取消", Cancel())]


def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("📋 使用清單", Menu(action="list")), _btn("🆕 開封", Menu(action="open"))],
            [_btn("➕ 新增品項", Menu(action="add")), _btn("🗂 品項管理", Menu(action="items"))],
            [_btn("↩️ 復原", Menu(action="undo"))],
        ]
    )


def quick_values(step: str, values: list[tuple[str, str]], *, columns: int = 4, cancel: bool = True) -> InlineKeyboardMarkup:
    """快捷值按鈕：values 為 (按鈕文字, 回傳值)。"""
    b = InlineKeyboardBuilder()
    for text, value in values:
        b.add(_btn(text, Quick(step=step, value=value)))
    b.adjust(columns)
    if cancel:
        b.row(*cancel_row())
    return b.as_markup()


def only_cancel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[cancel_row()])


def pick_item(views: list[ItemView], act: str | None = None) -> InlineKeyboardMarkup:
    """品項選單；act 為 None 時用於開封流程，否則用於品項管理。"""
    b = InlineKeyboardBuilder()
    for v in views:
        if act is None:
            b.add(_btn(v.name, OpenPick(item_id=v.id)))
        else:
            label = f"{v.name}（已停用）" if v.is_archived else v.name
            b.add(_btn(label, ItemAct(item_id=v.id, act=act)))
    b.adjust(2)
    b.row(*cancel_row())
    return b.as_markup()


def pick_location(locations: list[str]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.add(_btn("預設地點", LocPick(index=-1)))
    for i, loc in enumerate(locations):
        b.add(_btn(loc, LocPick(index=i)))
    b.adjust(3)
    b.row(*cancel_row())
    return b.as_markup()


def pick_multiplier() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("1x（一般）", MultPick(value="1")), _btn("2x（大包裝）", MultPick(value="2")), _btn("自訂", MultPick(value="c"))],
            cancel_row(),
        ]
    )


def list_keyboard(views: list[ItemView]) -> InlineKeyboardMarkup:
    """清單下方：每個使用中的項目一顆按鈕，尚未開封的品項提供開封捷徑。"""
    b = InlineKeyboardBuilder()
    for v in views:
        if v.cycles:
            for c in v.cycles:
                b.add(_btn(f"{v.name}｜{c.location}", CycleAct(cycle_id=c.id, act="show")))
        else:
            b.add(_btn(f"{v.name}｜開封", OpenPick(item_id=v.id)))
    b.adjust(2)
    b.row(_btn("🔄 重新整理", Menu(action="list")))
    return b.as_markup()


def cycle_menu(cycle_id: int, paused: bool) -> InlineKeyboardMarkup:
    rate_row = [_btn("調整頻率", CycleAct(cycle_id=cycle_id, act="rate"))]
    if not paused:
        rate_row.append(_btn("暫停使用", CycleAct(cycle_id=cycle_id, act="pause")))
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("✅ 已用罄", CycleAct(cycle_id=cycle_id, act="done"))],
            rate_row,
            [_btn("補貨 +1", CycleAct(cycle_id=cycle_id, act="r1")), _btn("補貨 +N", CycleAct(cycle_id=cycle_id, act="rn"))],
            [_btn("« 返回清單", Menu(action="list"))],
        ]
    )


def confirm_done(cycle_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("用罄並開封新品", CycleAct(cycle_id=cycle_id, act="done_new"))],
            [_btn("僅標記用罄", CycleAct(cycle_id=cycle_id, act="done_only"))],
            [_btn("« 返回", CycleAct(cycle_id=cycle_id, act="show"))],
        ]
    )


def back_to_list() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_btn("« 返回清單", Menu(action="list"))]])


def item_menu(v: ItemView) -> InlineKeyboardMarkup:
    i = v.id
    rows = [
        [_btn("修改名稱", ItemAct(item_id=i, act="name")), _btn("預設次數", ItemAct(item_id=i, act="rate"))],
        [_btn("提前提醒天數", ItemAct(item_id=i, act="lead")), _btn("安全庫存", ItemAct(item_id=i, act="safety"))],
        [_btn("單件預估天數", ItemAct(item_id=i, act="est")), _btn("盤點庫存", ItemAct(item_id=i, act="stock"))],
    ]
    if v.is_archived:
        rows.append([_btn("重新啟用品項", ItemAct(item_id=i, act="unarchive"))])
    else:
        rows.append([_btn("🆕 開封", OpenPick(item_id=i)), _btn("停用品項", ItemAct(item_id=i, act="archive"))])
    rows.append([_btn("« 返回品項管理", Menu(action="items"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_to_item(item_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_btn("« 返回品項", ItemAct(item_id=item_id, act="show"))]])


def undo_confirm(p: UndoPreview) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_btn("確認復原", UndoConfirm(action_id=p.action_id))], cancel_row()])
