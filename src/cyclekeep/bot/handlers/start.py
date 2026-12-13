"""/start、/cancel 與主選單。"""

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from cyclekeep.bot import keyboards as kb
from cyclekeep.bot.context import BotContext, reply
from cyclekeep.core.user_settings import ensure_user_settings

router = Router(name="start")

WELCOME = (
    "<b>CycleKeep 居家消耗品使用週期管理</b>\n\n"
    "/list 使用清單與單項操作\n"
    "/open 開封品項\n"
    "/add 新增品項\n"
    "/items 品項管理（設定、盤點、停用）\n"
    "/undo 復原上一步\n"
    "/cancel 取消目前的輸入"
)


@router.message(CommandStart())
async def start(message: Message, state: FSMContext, ctx: BotContext) -> None:
    await state.clear()
    async with ctx.tx() as s:
        await ensure_user_settings(s, message.from_user.id, ctx.timezone)
    await message.answer(WELCOME, reply_markup=kb.main_menu())


@router.message(Command("help", "menu"))
async def help_(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(WELCOME, reply_markup=kb.main_menu())


@router.message(Command("cancel"))
async def cancel_command(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("已取消。", reply_markup=kb.main_menu())


@router.callback_query(kb.Cancel.filter())
async def cancel_button(query: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await reply(query, "已取消。", kb.main_menu())
