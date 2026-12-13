"""/open：選品項 → 選或輸入地點 → 選倍率 → 開封。"""

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from cyclekeep.bot import keyboards as kb
from cyclekeep.bot.context import TEXT, BotContext, OpenFlow, prompt, reply
from cyclekeep.bot.texts import cycle_status, esc, num, parse_number
from cyclekeep.core import cycle_service, item_service, overview

router = Router(name="open")


@router.message(Command("open"))
@router.callback_query(kb.Menu.filter(F.action == "open"))
async def start_open(event: Message | CallbackQuery, state: FSMContext, ctx: BotContext) -> None:
    await state.clear()
    async with ctx.tx() as s:
        views = await overview.build_overview(s, event.from_user.id)
    if not views:
        await reply(event, "尚無品項。請先用 /add 新增正在使用的消耗品。", kb.main_menu())
        return
    await reply(event, "要開封哪個品項？", kb.pick_item(views))


@router.callback_query(kb.OpenPick.filter())
async def picked_item(query: CallbackQuery, state: FSMContext, ctx: BotContext, callback_data: kb.OpenPick) -> None:
    await state.clear()
    async with ctx.tx() as s:
        item = await item_service.get_item(s, query.from_user.id, callback_data.item_id)
        name = item.name
        locations = await item_service.known_locations(s, query.from_user.id)
    await state.set_state(OpenFlow.location)
    await state.update_data(item_id=callback_data.item_id, name=name, locations=locations)
    await prompt(query, state, f"開封「{esc(name)}」\n請選擇使用地點，或直接輸入新地點。", kb.pick_location(locations))


async def _ask_multiplier(event: Message | CallbackQuery, state: FSMContext, location: str | None) -> None:
    await state.update_data(location=location)
    await state.set_state(OpenFlow.mult)
    await prompt(event, state, f"地點：{esc(location or '預設地點')}\n容量倍率？", kb.pick_multiplier())


@router.callback_query(OpenFlow.location, kb.LocPick.filter())
async def picked_location(query: CallbackQuery, state: FSMContext, callback_data: kb.LocPick) -> None:
    locations: list[str] = (await state.get_data())["locations"]
    if callback_data.index >= len(locations):
        await query.answer("此按鈕已失效，請重新選擇。", show_alert=True)
        return
    location = None if callback_data.index < 0 else locations[callback_data.index]
    await _ask_multiplier(query, state, location)


@router.message(OpenFlow.location, TEXT)
async def typed_location(message: Message, state: FSMContext) -> None:
    await _ask_multiplier(message, state, message.text.strip() or None)


async def _open(event: Message | CallbackQuery, state: FSMContext, ctx: BotContext, multiplier: float) -> None:
    data = await state.get_data()
    user_id = event.from_user.id
    async with ctx.tx() as s:
        cycle = await cycle_service.open_cycle(
            s, user_id, data["item_id"], location=data.get("location"), size_multiplier=multiplier
        )
        cycle_id = cycle.id
        view = await overview.item_view(s, user_id, data["item_id"])
    c = next(c for c in view.cycles if c.id == cycle_id)
    text = (
        f"已開封：<b>{esc(view.name)}</b>（{esc(c.location)}，{num(c.size_multiplier)}x）\n"
        f"狀態：{cycle_status(c, ctx.tz, ctx.now())}\n"
        f"庫存 {view.stock_qty}"
    )
    await prompt(event, state, text, kb.back_to_list())
    await state.clear()


@router.callback_query(OpenFlow.mult, kb.MultPick.filter())
async def picked_multiplier(query: CallbackQuery, state: FSMContext, ctx: BotContext, callback_data: kb.MultPick) -> None:
    if callback_data.value == "c":
        await state.set_state(OpenFlow.custom_mult)
        await prompt(query, state, "請輸入容量倍率，例如 1.5", kb.only_cancel())
        return
    await _open(query, state, ctx, float(callback_data.value))


@router.message(OpenFlow.custom_mult, TEXT)
async def typed_multiplier(message: Message, state: FSMContext, ctx: BotContext) -> None:
    await _open(message, state, ctx, parse_number(message.text, allow_zero=False))
