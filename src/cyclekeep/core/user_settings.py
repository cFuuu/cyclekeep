"""個人提醒設定（規劃書 4.5）。

只 flush 不 commit，交易邊界由介面層負責。
"""

from sqlalchemy.ext.asyncio import AsyncSession

from cyclekeep.db.models import UserSettings


async def ensure_user_settings(session: AsyncSession, user_id: int, timezone: str) -> UserSettings:
    """取得使用者設定；第一次使用時以預設值建立（時區取系統設定）。"""
    settings = await session.get(UserSettings, user_id)
    if settings is None:
        settings = UserSettings(telegram_user_id=user_id, timezone=timezone)
        session.add(settings)
        await session.flush()
    return settings
