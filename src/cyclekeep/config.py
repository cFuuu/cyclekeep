"""環境變數設定，統一由此讀取。"""

from functools import lru_cache
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Telegram Bot token（Task 1.5 才需要，未設定時 Bot 無法啟動）
    tg_bot_token: SecretStr | None = None
    # 白名單 Telegram User ID，環境變數以逗號分隔，例如 "123,456"
    allowed_user_ids: Annotated[frozenset[int], NoDecode] = frozenset()
    # 資料庫連線字串；容器內預設放在 named volume 掛載的 /data
    db_url: str = "sqlite+aiosqlite:///./data/cyclekeep.db"
    # 使用者預設時區
    timezone: str = "Asia/Taipei"
    # 歷史平均取最近幾筆有效週期
    avg_window: int = Field(default=5, ge=1)
    # 有 token 時是否啟動 Bot（本機只想測網頁、避免與容器內 Bot 衝突時設為 false）
    bot_enabled: bool = True
    # 網頁介面；預設只綁定本機，不對外開放
    web_host: str = "127.0.0.1"
    web_port: int = 8000
    # 網頁使用的資料擁有者；未設定時使用白名單中最小的 User ID，與 Bot 共用資料
    web_owner_id: int | None = None

    @property
    def owner_id(self) -> int:
        if self.web_owner_id is not None:
            return self.web_owner_id
        return min(self.allowed_user_ids) if self.allowed_user_ids else 0

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def _parse_ids(cls, value: object) -> object:
        # 接受 "123, 456" 這種逗號分隔字串；空字串視為沒有任何白名單
        if isinstance(value, str):
            return frozenset(int(v) for v in value.split(",") if v.strip())
        return value

    @field_validator("timezone")
    @classmethod
    def _check_tz(cls, value: str) -> str:
        # ZoneInfoNotFoundError 屬於 KeyError，需轉成 ValueError 才會成為設定驗證錯誤
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"無效的時區：{value}") from exc
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
