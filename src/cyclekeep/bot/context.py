"""Handler 共用的執行環境、FSM 狀態與回覆輔助函式。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from aiogram import F
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 一般文字輸入（排除指令，讓流程中途輸入 /list 等指令時能切換到該指令）
TEXT = F.text & ~F.text.startswith("/")


@dataclass(frozen=True)
class BotContext:
    """由 Dispatcher 以 `ctx` 注入每個 handler。"""

    sessionmaker: async_sessionmaker[AsyncSession]
    timezone: str
    avg_window: int

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @staticmethod
    def now() -> datetime:
        return datetime.now(UTC)

    @asynccontextmanager
    async def tx(self) -> AsyncIterator[AsyncSession]:
        # 一次操作一個交易：handler 正常結束才 commit，拋出例外（含 DomainError）則 rollback
        async with self.sessionmaker() as session, session.begin():
            yield session


class AddItem(StatesGroup):
    name = State()
    unit = State()
    rate = State()
    lead = State()
    stock = State()
    est = State()


class OpenFlow(StatesGroup):
    location = State()
    mult = State()
    custom_mult = State()


class Input(StatesGroup):
    """單一數值或文字輸入；FSM 資料中的 kind 決定用途，target 為對象 ID。"""

    value = State()


async def reply(event: Message | CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None, *, edit: bool = True) -> None:
    """回覆使用者：按鈕觸發時預設就地更新原訊息，指令或文字輸入時送出新訊息。"""
    if isinstance(event, Message):
        await event.answer(text, reply_markup=markup)
        return
    await event.answer()
    if edit and isinstance(event.message, Message):
        try:
            await event.message.edit_text(text, reply_markup=markup)
            return
        except TelegramBadRequest as exc:
            # 內容完全相同時 Telegram 會拒絕編輯，視為成功
            if "message is not modified" in str(exc):
                return
    await event.bot.send_message(event.from_user.id, text, reply_markup=markup)


async def prompt(event: Message | CallbackQuery, state: FSMContext, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    """引導流程的提問：收掉上一則提問的按鈕，避免點到過期的選項。"""
    data = await state.get_data()
    old_id = data.get("prompt_id")
    chat_id = event.from_user.id
    if old_id is not None:
        try:
            await event.bot.edit_message_reply_markup(chat_id=chat_id, message_id=old_id, reply_markup=None)
        except TelegramBadRequest:
            pass
    if isinstance(event, CallbackQuery):
        await event.answer()
    sent = await event.bot.send_message(chat_id, text, reply_markup=markup)
    await state.update_data(prompt_id=sent.message_id)
