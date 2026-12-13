"""/undo：先顯示即將復原的操作，確認後才執行。"""

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from cyclekeep.bot import keyboards as kb
from cyclekeep.bot.context import BotContext, reply
from cyclekeep.bot.texts import esc, undo_text
from cyclekeep.core import actions

router = Router(name="undo")

NOTHING = "無可復原的操作。"


@router.message(Command("undo"))
@router.callback_query(kb.Menu.filter(F.action == "undo"))
async def show_undo(event: Message | CallbackQuery, state: FSMContext, ctx: BotContext) -> None:
    await state.clear()
    async with ctx.tx() as s:
        preview = await actions.peek_undo(s, event.from_user.id)
    if preview is None:
        await reply(event, NOTHING, kb.main_menu())
        return
    await reply(event, undo_text(preview, ctx.tz), kb.undo_confirm(preview))


@router.callback_query(kb.UndoConfirm.filter())
async def confirm_undo(query: CallbackQuery, ctx: BotContext, callback_data: kb.UndoConfirm) -> None:
    async with ctx.tx() as s:
        done = await actions.undo(s, query.from_user.id, callback_data.action_id)
        following = await actions.peek_undo(s, query.from_user.id)
    text = f"✅ 已復原：{esc(done.summary)}"
    if following is None:
        await reply(query, f"{text}\n\n{NOTHING}", kb.main_menu())
    else:
        # 支援連續復原：直接列出下一個可復原的操作
        await reply(query, f"{text}\n\n下一步：\n{undo_text(following, ctx.tz)}", kb.undo_confirm(following))
