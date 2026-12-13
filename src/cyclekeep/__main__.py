"""程式進入點：`python -m cyclekeep`。

啟動順序：套用資料庫遷移 → 同一個事件迴圈內執行網頁與（有 token 時）Telegram Bot。
"""

import asyncio
import logging

import uvicorn

from cyclekeep.api.main import create_app
from cyclekeep.config import Settings, get_settings
from cyclekeep.db.migrate import upgrade_to_head
from cyclekeep.db.session import create_engine, create_sessionmaker

log = logging.getLogger("cyclekeep")


async def run(settings: Settings) -> None:
    engine = create_engine(settings.db_url)
    sessionmaker = create_sessionmaker(engine)

    server = uvicorn.Server(
        uvicorn.Config(create_app(settings, sessionmaker), host=settings.web_host, port=settings.web_port, log_level="info")
    )
    tasks = [asyncio.create_task(server.serve(), name="web")]
    log.info("網頁介面：http://%s:%s", "localhost" if settings.web_host in ("127.0.0.1", "0.0.0.0") else settings.web_host, settings.web_port)

    if settings.tg_bot_token is not None and settings.bot_enabled:
        from cyclekeep.bot.main import run_bot

        tasks.append(asyncio.create_task(run_bot(settings, sessionmaker), name="bot"))
    else:
        log.info("未啟動 Telegram Bot（未設定 TG_BOT_TOKEN 或 BOT_ENABLED=false）")

    try:
        # 任一服務結束（例如 Ctrl+C 讓網頁停止）就一併關閉其他服務
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            task.result()
    finally:
        await engine.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    upgrade_to_head(settings.db_url)
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
