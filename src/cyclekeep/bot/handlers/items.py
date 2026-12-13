"""/items：品項管理（修改參數、盤點、停用）與各種單一數值輸入。"""

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from cyclekeep.bot import keyboards as kb
from cyclekeep.bot.context import TEXT, BotContext, Input, prompt, reply
from cyclekeep.bot.handlers.listing import cycle_screen
from cyclekeep.bot.texts import esc, item_text, num, parse_int, parse_number, parse_rate
from cyclekeep.core import calculator, cycle_service, item_service, overview

router = Router(name="items")

# 每個可修改欄位的提問文字
PROMPTS = {
    "name": "請輸入新的品項名稱",
    "rate": "請輸入預設使用頻率，例如「2」（每日）或「每週 14」",
    "lead": "請輸入提前提醒天數",
    "safety": "請輸入安全庫存數量",
    "est": "請輸入單件預估使用天數；輸入 0 代表清除",
    "stock": "請輸入盤點後的庫存數量",
}


async def item_screen(s: AsyncSession, user_id: int, item_id: int, ctx: BotContext) -> tuple[str, InlineKeyboardMarkup]:
    view = await overview.item_view(s, user_id, item_id)
    return item_text(view, ctx.tz, ctx.now()), kb.item_menu(view)


@router.message(Command("items"))
@router.callback_query(kb.Menu.filter(F.action == "items"))
async def show_items(event: Message | CallbackQuery, state: FSMContext, ctx: BotContext) -> None:
    await state.clear()
    async with ctx.tx() as s:
        views = await overview.build_overview(s, event.from_user.id, include_archived=True)
    if not views:
        await reply(event, "尚無品項。請先用 /add 新增正在使用的消耗品。", kb.main_menu())
        return
    await reply(event, "品項管理：請選擇品項", kb.pick_item(views, act="show"))


@router.callback_query(kb.ItemAct.filter(F.act == "show"))
async def show_item(query: CallbackQuery, state: FSMContext, ctx: BotContext, callback_data: kb.ItemAct) -> None:
    await state.clear()
    async with ctx.tx() as s:
        text, markup = await item_screen(s, query.from_user.id, callback_data.item_id, ctx)
    await reply(query, text, markup)


@router.callback_query(kb.ItemAct.filter(F.act.in_({"archive", "unarchive"})))
async def archive(query: CallbackQuery, ctx: BotContext, callback_data: kb.ItemAct) -> None:
    user_id = query.from_user.id
    archived = callback_data.act == "archive"
    async with ctx.tx() as s:
        await item_service.set_archived(s, user_id, callback_data.item_id, archived)
        text, markup = await item_screen(s, user_id, callback_data.item_id, ctx)
    await reply(query, f"✅ {'已停用品項' if archived else '已重新啟用品項'}\n\n{text}", markup)


@router.callback_query(kb.ItemAct.filter(F.act.in_(set(PROMPTS))))
async def ask_field(query: CallbackQuery, state: FSMContext, callback_data: kb.ItemAct) -> None:
    await state.clear()
    await state.set_state(Input.value)
    await state.update_data(kind=f"item_{callback_data.act}", target=callback_data.item_id)
    await prompt(query, state, PROMPTS[callback_data.act], kb.only_cancel())


@router.message(Input.value, TEXT)
async def got_input(message: Message, state: FSMContext, ctx: BotContext) -> None:
    """依 FSM 資料中的 kind 套用輸入值，完成後顯示對應的畫面。"""
    data = await state.get_data()
    kind, target = data["kind"], data["target"]
    user_id = message.from_user.id
    raw = message.text

    async with ctx.tx() as s:
        if kind == "cycle_rate":
            value, weekly = parse_rate(raw)
            daily = calculator.weekly_to_daily(value) if weekly else value
            await cycle_service.change_rate(s, user_id, target, daily)
            headline = "已暫停使用" if daily == 0 else f"已更新頻率為每日 {num(daily)} 次"
            text, markup = await cycle_screen(s, user_id, target, ctx)
        elif kind == "restock":
            qty = parse_int(raw, minimum=1)
            item = await item_service.restock(s, user_id, target, qty)
            headline = f"已補貨 +{qty}：{item.name}"
            back_cycle = data.get("back_cycle")
            if back_cycle is not None:
                text, markup = await cycle_screen(s, user_id, back_cycle, ctx)
            else:
                text, markup = await item_screen(s, user_id, target, ctx)
        else:
            field = kind.removeprefix("item_")
            if field == "stock":
                qty = parse_int(raw)
                await item_service.adjust_stock(s, user_id, target, qty)
                headline = f"已更新庫存數量為 {qty}"
            else:
                if field == "name":
                    fields = {"name": raw}
                elif field == "rate":
                    value, weekly = parse_rate(raw)
                    fields = {"default_daily_rate": calculator.weekly_to_daily(value) if weekly else value}
                elif field == "lead":
                    fields = {"lead_time_days": parse_int(raw)}
                elif field == "safety":
                    fields = {"safety_stock": parse_int(raw)}
                else:  # est
                    est = parse_number(raw)
                    fields = {"est_days": est if est > 0 else None}
                await item_service.update_item(s, user_id, target, **fields)
                headline = "已儲存設定"
            text, markup = await item_screen(s, user_id, target, ctx)

    await prompt(message, state, f"✅ {esc(headline)}\n\n{text}", markup)
    await state.clear()
