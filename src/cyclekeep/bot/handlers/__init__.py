"""指令與按鈕回呼處理；順序即比對優先順序。"""

from aiogram import Router
from aiogram.types import CallbackQuery, Message

from cyclekeep.bot import keyboards as kb
from cyclekeep.bot.handlers import add, items, listing, open_cycle, start, undo

fallback = Router(name="fallback")


@fallback.message()
async def unknown_message(message: Message) -> None:
    await message.answer("請使用下方選單或指令操作。", reply_markup=kb.main_menu())


@fallback.callback_query()
async def stale_button(query: CallbackQuery) -> None:
    # 流程已結束或已切換時點到舊提問的按鈕
    await query.answer("此按鈕已失效，請重新操作。", show_alert=True)


def routers() -> list[Router]:
    return [start.router, add.router, open_cycle.router, listing.router, items.router, undo.router, fallback]
