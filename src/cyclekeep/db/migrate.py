"""以程式方式套用資料庫遷移（容器啟動時呼叫，不需 entrypoint.sh）。

根目錄 alembic.ini 僅供開發時使用 CLI；該檔須維持純 ASCII，
因 Windows 上 Alembic 以系統編碼（cp950）讀取設定檔。
"""

from alembic import command
from alembic.config import Config

from cyclekeep.db.session import ensure_sqlite_dir


def alembic_config(db_url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", "cyclekeep.db:migrations")
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.attributes["configure_logger"] = False
    return cfg


def upgrade_to_head(db_url: str) -> None:
    """必須在事件迴圈啟動前呼叫（env.py 內部使用 asyncio.run）。"""
    ensure_sqlite_dir(db_url)
    command.upgrade(alembic_config(db_url), "head")
