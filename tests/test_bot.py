"""Telegram Bot 流程測試：以假的 Bot session 攔截所有 API 呼叫，不連線 Telegram。"""

from datetime import UTC, datetime

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, TelegramMethod
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, Update, User
from sqlalchemy import func, select

from cyclekeep.bot.context import BotContext
from cyclekeep.bot.main import build_dispatcher
from cyclekeep.config import Settings
from cyclekeep.db.models import Base, Item, UserSettings
from cyclekeep.db.session import create_engine, create_sessionmaker

USER = 1001
STRANGER = 9999


class FakeSession(BaseSession):
    """記錄 Bot 送出的每個請求，並回傳最小可用的假結果。"""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod] = []
        self._next_id = 100

    async def make_request(self, bot: Bot, method: TelegramMethod, timeout: int | None = None) -> object:
        self.calls.append(method)
        if method.__returning__ is bool:
            return True
        self._next_id += 1
        chat_id = getattr(method, "chat_id", None) or USER
        return Message(
            message_id=self._next_id,
            date=datetime.now(UTC),
            chat=Chat(id=chat_id, type="private"),
            text=getattr(method, "text", None),
        )

    async def stream_content(self, *args: object, **kwargs: object):  # pragma: no cover
        raise NotImplementedError

    async def close(self) -> None:
        pass


class Conversation:
    """模擬使用者在私訊中打字與點按鈕。"""

    def __init__(self, dp, bot: Bot, session: FakeSession) -> None:
        self.dp, self.bot, self.session = dp, bot, session
        self._update_id = 0

    def _user(self, user_id: int) -> User:
        return User(id=user_id, is_bot=False, first_name="測試")

    async def send(self, text: str, user_id: int = USER) -> None:
        self._update_id += 1
        msg = Message(
            message_id=self._update_id,
            date=datetime.now(UTC),
            chat=Chat(id=user_id, type="private"),
            from_user=self._user(user_id),
            text=text,
        )
        await self.dp.feed_update(self.bot, Update(update_id=self._update_id, message=msg))

    def _find_button(self, label: str) -> tuple[int, str]:
        # 由新到舊找出含有此按鈕的訊息
        for call, result_id in reversed(self._messages()):
            markup = getattr(call, "reply_markup", None)
            if isinstance(markup, InlineKeyboardMarkup):
                for row in markup.inline_keyboard:
                    for b in row:
                        if b.text == label:
                            return result_id, b.callback_data
        raise AssertionError(f"找不到按鈕：{label}")

    def _messages(self) -> list[tuple[TelegramMethod, int]]:
        # 依序配對送出的訊息與其 message_id（編輯則沿用原 ID）
        out, next_id = [], 100
        for call in self.session.calls:
            if call.__returning__ is bool:
                continue
            next_id += 1
            if isinstance(call, SendMessage):
                out.append((call, next_id))
            elif isinstance(call, EditMessageText):
                out.append((call, call.message_id))
        return out

    async def click(self, label: str, user_id: int = USER) -> None:
        message_id, data = self._find_button(label)
        await self.click_data(data, message_id, user_id)

    async def click_data(self, data: str, message_id: int = 1, user_id: int = USER) -> None:
        self._update_id += 1
        query = CallbackQuery(
            id=str(self._update_id),
            from_user=self._user(user_id),
            chat_instance="test",
            data=data,
            message=Message(message_id=message_id, date=datetime.now(UTC), chat=Chat(id=user_id, type="private"), text="-"),
        )
        await self.dp.feed_update(self.bot, Update(update_id=self._update_id, callback_query=query))

    def last_text(self) -> str:
        return self._messages()[-1][0].text

    def alerts(self) -> list[str]:
        return [c.text for c in self.session.calls if isinstance(c, AnswerCallbackQuery) and c.text]


_dispatcher = None


def _get_dispatcher(maker):
    # handler 的 Router 是模組層級物件，只能掛到一個 Dispatcher，因此所有測試共用；
    # 每個測試換上新的資料庫與 FSM 儲存，彼此不互相影響
    global _dispatcher
    if _dispatcher is None:
        settings = Settings(_env_file=None, tg_bot_token="42:TEST", allowed_user_ids=frozenset({USER}))
        _dispatcher = build_dispatcher(settings, maker)
    _dispatcher["ctx"] = BotContext(sessionmaker=maker, timezone="Asia/Taipei", avg_window=5)
    _dispatcher.fsm.storage = MemoryStorage()
    return _dispatcher


@pytest.fixture
async def chat():
    engine = create_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = create_sessionmaker(engine)
    session = FakeSession()
    bot = Bot(token="42:TEST", session=session)
    conv = Conversation(_get_dispatcher(maker), bot, session)
    conv.maker = maker
    yield conv
    await engine.dispose()


async def _stock(chat: Conversation) -> int:
    async with chat.maker() as s:
        return (await s.execute(select(Item.stock_qty))).scalar_one()


async def test_full_flow(chat: Conversation) -> None:
    # /start 建立個人設定並顯示主選單
    await chat.send("/start")
    assert "CycleKeep" in chat.last_text()
    async with chat.maker() as s:
        assert await s.get(UserSettings, USER) is not None

    # /add：名稱 → 每週 14 次 → 提前 3 天 → 庫存 1 → 預估 30 天
    await chat.click("➕ 新增品項")
    await chat.send("洗手乳")
    await chat.click("每週")
    await chat.send("14")
    assert "每日 2 次" in chat.last_text()
    await chat.click("3")
    await chat.click("1")
    await chat.send("30")
    assert "已新增品項" in chat.last_text()

    # /open：地點輸入「浴室」、倍率 1x，開封扣 1 件庫存
    await chat.click("🆕 立即開封")
    await chat.send("浴室")
    await chat.click("1x（一般）")
    assert "已開封" in chat.last_text() and "浴室" in chat.last_text()
    assert await _stock(chat) == 0

    # /list 顯示剩餘天數，點選項目後調整頻率
    await chat.send("/list")
    assert "洗手乳" in chat.last_text() and "剩餘 30 天" in chat.last_text()
    await chat.click("洗手乳｜浴室")
    await chat.click("調整頻率")
    await chat.send("每週 7")
    assert "已更新頻率為每日 1 次" in chat.last_text()

    # 補貨 +1 與 +N
    await chat.click("補貨 +1")
    assert "已補貨 +1" in chat.last_text()
    await chat.click("補貨 +N")
    await chat.send("2")
    assert "已補貨 +2" in chat.last_text()
    assert await _stock(chat) == 3

    # 用罄並開封新品：扣 1 件庫存
    await chat.click("✅ 已用罄")
    await chat.click("用罄並開封新品")
    assert "已標記用罄並開封新品" in chat.last_text()
    assert await _stock(chat) == 2

    # /undo：先預覽，確認後復原
    await chat.send("/undo")
    assert "即將復原：<b>用罄：洗手乳（浴室），並開封新品</b>" in chat.last_text()
    await chat.click("確認復原")
    assert "已復原：用罄：洗手乳（浴室），並開封新品" in chat.last_text()
    assert await _stock(chat) == 3


async def test_stranger_is_rejected(chat: Conversation) -> None:
    await chat.send("/start", user_id=STRANGER)
    assert chat.last_text() == "此 Bot 僅限授權帳號使用。"
    async with chat.maker() as s:
        assert (await s.execute(select(func.count()).select_from(UserSettings))).scalar_one() == 0


async def test_invalid_input_keeps_step(chat: Conversation) -> None:
    await chat.send("/add")
    await chat.send("牙膏")
    await chat.click("每日")
    await chat.send("abc")
    assert chat.last_text() == "⚠️ 請輸入數字"
    # 仍停在同一步，重新輸入即可繼續
    await chat.send("2")
    assert "提前幾天提醒" in chat.last_text()


async def test_domain_error_shows_message(chat: Conversation) -> None:
    for _ in range(2):
        await chat.send("/add")
        await chat.send("牙膏")
        await chat.click("每日")
        await chat.click("2")
        await chat.click("3")
        await chat.click("0")
        await chat.click("略過")
    assert "已有名為「牙膏」的品項" in chat.alerts()


async def test_stale_quick_button_is_ignored(chat: Conversation) -> None:
    await chat.send("/add")
    await chat.send("牙膏")
    await chat.click("每日")
    await chat.click("2")  # 頻率步驟的按鈕
    # 已進入提前天數步驟，再點頻率步驟的舊按鈕應被忽略
    before = chat.last_text()
    await chat.click_data("q:rate:5")
    assert "此按鈕已失效，請使用最新的提問。" in chat.alerts()
    assert chat.last_text() == before


async def test_cancel_clears_flow(chat: Conversation) -> None:
    await chat.send("/add")
    await chat.send("/cancel")
    assert chat.last_text() == "已取消。"
    await chat.send("洗手乳")
    assert chat.last_text() == "請使用下方選單或指令操作。"
