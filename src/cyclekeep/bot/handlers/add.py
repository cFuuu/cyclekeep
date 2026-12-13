"""/add：引導式新增品項（名稱 → 頻率 → 提前天數 → 庫存 → 選填預估天數）。"""

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from cyclekeep.bot import keyboards as kb
from cyclekeep.bot.context import TEXT, AddItem, BotContext, prompt
from cyclekeep.bot.texts import esc, num, parse_int, parse_number
from cyclekeep.core import item_service
from cyclekeep.core.errors import InvalidInputError
from cyclekeep.core.item_service import MAX_NAME_LENGTH

router = Router(name="add")

SKIP = "skip"


def _quick(step: str, values: list[tuple[str, str]], columns: int = 4) -> InlineKeyboardMarkup:
    return kb.quick_values(step, values, columns=columns)


async def _answer_of(event: Message | CallbackQuery, callback_data: kb.Quick | None, step: str) -> str | None:
    """取出這一步的答案；點到其他步驟的過期按鈕時回傳 None。"""
    if isinstance(event, Message):
        return event.text
    if callback_data is None or callback_data.step != step:
        await event.answer("此按鈕已失效，請使用最新的提問。", show_alert=True)
        return None
    return callback_data.value


@router.message(Command("add"))
@router.callback_query(kb.Menu.filter(F.action == "add"))
async def start_add(event: Message | CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(AddItem.name)
    await prompt(event, state, "新增品項（1/5）\n請輸入品項名稱，例如：洗手乳", kb.only_cancel())


@router.message(AddItem.name, TEXT)
async def got_name(message: Message, state: FSMContext) -> None:
    name = message.text.strip()
    if not name:
        raise InvalidInputError("品項名稱不可空白")
    if len(name) > MAX_NAME_LENGTH:
        raise InvalidInputError(f"品項名稱不可超過 {MAX_NAME_LENGTH} 字")
    await state.update_data(name=name)
    await state.set_state(AddItem.unit)
    await prompt(
        message, state, f"新增品項（2/5）：{esc(name)}\n使用頻率以每日或每週計算？",
        _quick("unit", [("每日", "d"), ("每週", "w")], columns=2),
    )


@router.callback_query(AddItem.unit, kb.Quick.filter())
async def got_unit(query: CallbackQuery, state: FSMContext, callback_data: kb.Quick) -> None:
    unit = await _answer_of(query, callback_data, "unit")
    if unit is None:
        return
    await state.update_data(weekly=unit == "w")
    await state.set_state(AddItem.rate)
    label = "每週" if unit == "w" else "每日"
    values = [("7", "7"), ("14", "14"), ("21", "21")] if unit == "w" else [("1", "1"), ("2", "2"), ("3", "3"), ("5", "5")]
    await prompt(query, state, f"新增品項（2/5）\n{label}使用幾次？可點選或直接輸入數字。", _quick("rate", values))


@router.message(AddItem.rate, TEXT)
@router.callback_query(AddItem.rate, kb.Quick.filter())
async def got_rate(event: Message | CallbackQuery, state: FSMContext, callback_data: kb.Quick | None = None) -> None:
    raw = await _answer_of(event, callback_data, "rate")
    if raw is None:
        return
    value = parse_number(raw, allow_zero=False)
    daily = value / 7 if (await state.get_data()).get("weekly") else value
    await state.update_data(rate=daily)
    await state.set_state(AddItem.lead)
    await prompt(
        event, state, f"新增品項（3/5）\n預設頻率：每日 {num(daily)} 次\n提前幾天提醒？",
        _quick("lead", [("1", "1"), ("3", "3"), ("5", "5"), ("7", "7")]),
    )


@router.message(AddItem.lead, TEXT)
@router.callback_query(AddItem.lead, kb.Quick.filter())
async def got_lead(event: Message | CallbackQuery, state: FSMContext, callback_data: kb.Quick | None = None) -> None:
    raw = await _answer_of(event, callback_data, "lead")
    if raw is None:
        return
    await state.update_data(lead=parse_int(raw))
    await state.set_state(AddItem.stock)
    await prompt(
        event, state, "新增品項（4/5）\n目前庫存幾件（未開封）？",
        _quick("stock", [("0", "0"), ("1", "1"), ("2", "2"), ("3", "3")]),
    )


@router.message(AddItem.stock, TEXT)
@router.callback_query(AddItem.stock, kb.Quick.filter())
async def got_stock(event: Message | CallbackQuery, state: FSMContext, callback_data: kb.Quick | None = None) -> None:
    raw = await _answer_of(event, callback_data, "stock")
    if raw is None:
        return
    await state.update_data(stock=parse_int(raw))
    await state.set_state(AddItem.est)
    await prompt(
        event, state,
        "新增品項（5/5）\n單件預估使用天數？（選填）\n略過時，首件僅記錄使用時間，用罄後依實際用量開始預測。",
        _quick("est", [("略過", SKIP), ("30", "30"), ("60", "60"), ("90", "90")]),
    )


@router.message(AddItem.est, TEXT)
@router.callback_query(AddItem.est, kb.Quick.filter())
async def got_est(event: Message | CallbackQuery, state: FSMContext, ctx: BotContext, callback_data: kb.Quick | None = None) -> None:
    raw = await _answer_of(event, callback_data, "est")
    if raw is None:
        return
    est = None if raw == SKIP else parse_number(raw, allow_zero=False)
    data = await state.get_data()
    async with ctx.tx() as s:
        item = await item_service.create_item(
            s,
            event.from_user.id,
            name=data["name"],
            default_daily_rate=data["rate"],
            lead_time_days=data["lead"],
            stock_qty=data["stock"],
            est_days=est,
        )
        item_id, name = item.id, item.name
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🆕 立即開封", callback_data=kb.OpenPick(item_id=item_id).pack())],
            [InlineKeyboardButton(text="📋 使用清單", callback_data=kb.Menu(action="list").pack())],
        ]
    )
    await prompt(event, state, f"已新增品項：<b>{esc(name)}</b>", markup)
    # 先送出結果（同時收掉上一則提問的按鈕）再結束流程
    await state.clear()
