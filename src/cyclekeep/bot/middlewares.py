"""Bot 全域 middleware 與錯誤處理。"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import ErrorEvent, TelegramObject, Update, User

from cyclekeep.core.errors import DomainError

log = logging.getLogger(__name__)

DENIED_TEXT = "此 Bot 僅限授權帳號使用。"


class WhitelistMiddleware(BaseMiddleware):
    """非白名單使用者的所有更新一律拒絕，不進入任何 handler。"""

    def __init__(self, allowed: frozenset[int]) -> None:
        self.allowed = allowed

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user: User | None = data.get("event_from_user")
        if user is not None and user.id in self.allowed:
            return await handler(event, data)

        log.warning("拒絕非白名單使用者的請求：user_id=%s", user.id if user else None)
        if isinstance(event, Update):
            if event.message is not None:
                await event.message.answer(DENIED_TEXT)
            elif event.callback_query is not None:
                await event.callback_query.answer(DENIED_TEXT, show_alert=True)
        return None


async def on_domain_error(event: ErrorEvent) -> None:
    """業務規則錯誤：訊息本身就是給使用者看的說明，直接回覆；交易已在 handler 內回滾。"""
    message = event.exception.message if isinstance(event.exception, DomainError) else "發生錯誤"
    update = event.update
    if update.callback_query is not None:
        await update.callback_query.answer(message, show_alert=True)
    elif update.message is not None:
        await update.message.answer(f"⚠️ {message}")
