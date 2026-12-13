"""/list：使用清單與單一週期的操作（用罄、調整頻率、補貨）。"""

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from cyclekeep.bot import keyboards as kb
from cyclekeep.bot.context import BotContext, Input, prompt, reply
from cyclekeep.bot.texts import cycle_text, esc, list_text
from cyclekeep.core import cycle_service, item_service, overview
from cyclekeep.core.errors import ConflictError

router = Router(name="list")


async def list_screen(s: AsyncSession, user_id: int, ctx: BotContext) -> tuple[str, InlineKeyboardMarkup]:
    views = await overview.build_overview(s, user_id)
    return list_text(views, ctx.tz, ctx.now()), kb.list_keyboard(views)


async def cycle_screen(s: AsyncSession, user_id: int, cycle_id: int, ctx: BotContext) -> tuple[str, InlineKeyboardMarkup]:
    cycle = await cycle_service.get_cycle(s, user_id, cycle_id)
    view = await overview.item_view(s, user_id, cycle.item_id)
    c = next((c for c in view.cycles if c.id == cycle_id), None)
    if c is None:
        raise ConflictError("此週期已結算")
    return cycle_text(view, c, ctx.tz, ctx.now()), kb.cycle_menu(cycle_id, c.estimate.paused)


@router.message(Command("list"))
@router.callback_query(kb.Menu.filter(F.action == "list"))
async def show_list(event: Message | CallbackQuery, state: FSMContext, ctx: BotContext) -> None:
    await state.clear()
    async with ctx.tx() as s:
        text, markup = await list_screen(s, event.from_user.id, ctx)
    await reply(event, text, markup)


@router.callback_query(kb.CycleAct.filter(F.act == "show"))
async def show_cycle(query: CallbackQuery, state: FSMContext, ctx: BotContext, callback_data: kb.CycleAct) -> None:
    await state.clear()
    async with ctx.tx() as s:
        text, markup = await cycle_screen(s, query.from_user.id, callback_data.cycle_id, ctx)
    await reply(query, text, markup)


@router.callback_query(kb.CycleAct.filter(F.act == "done"))
async def ask_done(query: CallbackQuery, ctx: BotContext, callback_data: kb.CycleAct) -> None:
    async with ctx.tx() as s:
        cycle = await cycle_service.get_cycle(s, query.from_user.id, callback_data.cycle_id)
        label = f"{cycle.item.name}（{cycle.location}）"
    await reply(query, f"確認 <b>{esc(label)}</b> 今天已用罄？", kb.confirm_done(callback_data.cycle_id))


@router.callback_query(kb.CycleAct.filter(F.act.in_({"done_new", "done_only"})))
async def complete(query: CallbackQuery, ctx: BotContext, callback_data: kb.CycleAct) -> None:
    user_id = query.from_user.id
    open_new = callback_data.act == "done_new"
    async with ctx.tx() as s:
        result = await cycle_service.complete_cycle(
            s, user_id, callback_data.cycle_id, open_new=open_new, avg_window=ctx.avg_window
        )
        item = result.cycle.item
        headline = f"已標記用罄並開封新品：{item.name}" if open_new else f"已標記用罄：{item.name}"
        if result.new_cycle is not None:
            text, markup = await cycle_screen(s, user_id, result.new_cycle.id, ctx)
        else:
            text, markup = await list_screen(s, user_id, ctx)
    await reply(query, f"✅ {esc(headline)}\n\n{text}", markup)


@router.callback_query(kb.CycleAct.filter(F.act == "pause"))
async def pause(query: CallbackQuery, ctx: BotContext, callback_data: kb.CycleAct) -> None:
    user_id = query.from_user.id
    async with ctx.tx() as s:
        await cycle_service.change_rate(s, user_id, callback_data.cycle_id, 0)
        text, markup = await cycle_screen(s, user_id, callback_data.cycle_id, ctx)
    await reply(query, f"✅ 已暫停使用\n\n{text}", markup)


@router.callback_query(kb.CycleAct.filter(F.act == "r1"))
async def restock_one(query: CallbackQuery, ctx: BotContext, callback_data: kb.CycleAct) -> None:
    user_id = query.from_user.id
    async with ctx.tx() as s:
        cycle = await cycle_service.get_cycle(s, user_id, callback_data.cycle_id)
        item = await item_service.restock(s, user_id, cycle.item_id, 1)
        headline = f"已補貨 +1：{item.name}"
        text, markup = await cycle_screen(s, user_id, callback_data.cycle_id, ctx)
    await reply(query, f"✅ {esc(headline)}\n\n{text}", markup)


@router.callback_query(kb.CycleAct.filter(F.act == "rate"))
async def ask_rate(query: CallbackQuery, state: FSMContext, callback_data: kb.CycleAct) -> None:
    await state.clear()
    await state.set_state(Input.value)
    await state.update_data(kind="cycle_rate", target=callback_data.cycle_id)
    await prompt(query, state, "請輸入新的使用頻率，例如「2」（每日）或「每週 14」；輸入 0 代表暫停使用。", kb.only_cancel())


@router.callback_query(kb.CycleAct.filter(F.act == "rn"))
async def ask_restock(query: CallbackQuery, state: FSMContext, ctx: BotContext, callback_data: kb.CycleAct) -> None:
    async with ctx.tx() as s:
        cycle = await cycle_service.get_cycle(s, query.from_user.id, callback_data.cycle_id)
        item_id = cycle.item_id
    await state.clear()
    await state.set_state(Input.value)
    await state.update_data(kind="restock", target=item_id, back_cycle=callback_data.cycle_id)
    await prompt(query, state, "請輸入補貨數量", kb.only_cancel())
