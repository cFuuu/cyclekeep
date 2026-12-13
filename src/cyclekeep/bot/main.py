"""Telegram Bot 進入點：由 `cyclekeep.__main__` 在與網頁相同的事件迴圈中啟動。"""

import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import ExceptionTypeFilter
from aiogram.types import BotCommand
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cyclekeep.bot.context import BotContext
from cyclekeep.bot.handlers import routers
from cyclekeep.bot.middlewares import WhitelistMiddleware, on_domain_error
from cyclekeep.config import Settings
from cyclekeep.core.errors import DomainError

log = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="list", description="使用清單與單項操作"),
    BotCommand(command="open", description="開封品項"),
    BotCommand(command="add", description="新增品項"),
    BotCommand(command="items", description="品項管理"),
    BotCommand(command="undo", description="復原上一步"),
    BotCommand(command="cancel", description="取消目前的輸入"),
    BotCommand(command="start", description="主選單"),
]


def build_dispatcher(settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]) -> Dispatcher:
    dp = Dispatcher(ctx=BotContext(sessionmaker=sessionmaker, timezone=settings.timezone, avg_window=settings.avg_window))
    dp.update.outer_middleware(WhitelistMiddleware(settings.allowed_user_ids))
    dp.errors.register(on_domain_error, ExceptionTypeFilter(DomainError))
    dp.include_routers(*routers())
    return dp


def create_bot(settings: Settings) -> Bot:
    return Bot(
        token=settings.tg_bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


async def run_bot(settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    if not settings.allowed_user_ids:
        log.warning("ALLOWED_USER_IDS 未設定，Bot 會拒絕所有使用者")
    bot = create_bot(settings)
    dp = build_dispatcher(settings, sessionmaker)
    await bot.set_my_commands(COMMANDS)
    log.info("Telegram Bot 已啟動")
    # 訊號由 uvicorn 處理；Bot 隨主程式取消而結束（start_polling 結束時會關閉 bot session）
    await dp.start_polling(bot, handle_signals=False)
