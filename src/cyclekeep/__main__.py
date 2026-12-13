"""程式進入點：`python -m cyclekeep`。"""

import logging
import sys

from cyclekeep.config import get_settings


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    if settings.tg_bot_token is None:
        logging.error("未設定 TG_BOT_TOKEN，請在 .env 填入後再啟動")
        sys.exit(1)
    # Bot 啟動流程於 Task 1.5 實作
    logging.error("Bot 尚未實作（Task 1.5）")
    sys.exit(1)


if __name__ == "__main__":
    main()
