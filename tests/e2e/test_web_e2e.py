"""網頁 E2E 測試：以 Playwright 操作真實瀏覽器跑完整流程。

需先安裝瀏覽器：uv run playwright install chromium
"""

import datetime as dt
import re
import socket
import threading
import time

import pytest
import uvicorn

from cyclekeep.api.main import create_app
from cyclekeep.config import Settings
from cyclekeep.db.migrate import upgrade_to_head
from cyclekeep.db.session import create_engine, create_sessionmaker

pytestmark = pytest.mark.e2e

sync_api = pytest.importorskip("playwright.sync_api")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server_url(tmp_path_factory):
    db = tmp_path_factory.mktemp("e2e") / "e2e.db"
    url = f"sqlite+aiosqlite:///{db.as_posix()}"
    upgrade_to_head(url)
    settings = Settings(_env_file=None, db_url=url, allowed_user_ids="42")
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings, create_sessionmaker(create_engine(url))), port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("測試伺服器未能啟動")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def page(server_url):
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:  # 未安裝瀏覽器時略過，而非失敗
            pytest.skip(f"無法啟動 Chromium：{exc}")
        pg = browser.new_page(viewport={"width": 1280, "height": 900})
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(server_url)
        yield pg
        browser.close()
        assert errors == [], f"頁面發生 JavaScript 錯誤：{errors}"


def expect_toast(page, text: str) -> None:
    sync_api.expect(page.locator("#toast")).to_contain_text(text)


def close_dialog(page) -> None:
    page.get_by_role("button", name="關閉").click()
    sync_api.expect(page.locator("#dialog")).not_to_be_visible()


def test_full_flow(page):
    expect = sync_api.expect
    expect(page.get_by_text("還沒有任何品項")).to_be_visible()

    # 新增品項
    page.locator("#add-item-btn").click()
    form = page.locator("#add-item-form")
    form.locator("[name=name]").fill("洗手乳")
    form.locator("[name=rate]").fill("3")
    form.locator("[name=stock]").fill("2")
    form.locator("[name=est]").fill("30")
    form.get_by_role("button", name="新增品項").click()
    expect_toast(page, "已新增品項：洗手乳")

    # 新增後直接進入品項對話框開瓶，開瓶日期設為 10 天前
    open_form = page.locator("#open-form")
    open_form.locator("[name=location]").fill("浴室")
    ten_days_ago = (dt.date.today() - dt.timedelta(days=10)).isoformat()
    open_form.locator("[name=date]").fill(ten_days_ago)
    open_form.get_by_role("button", name="開瓶").click()
    expect_toast(page, "已開瓶：洗手乳（浴室）")
    expect(page.locator("#dialog")).to_contain_text("備品")
    close_dialog(page)

    bottle = page.locator(".bottle", has_text="浴室")
    # 開瓶時間為當天 00:00，剩餘天數依測試當下時刻落在 19~20 天
    expect(bottle).to_contain_text(re.compile(r"剩 (19|20) 天"))
    expect(page.locator(".shelf")).to_contain_text("備品 1")

    # 調整頻率：每週 14 次 = 每日 2 次 → 剩 60 次需 30 天
    bottle.click()
    rate_form = page.locator("#rate-form")
    rate_form.locator("[name=unit]").select_option("weekly")
    rate_form.locator("[name=rate]").fill("14")
    rate_form.get_by_role("button", name="更新頻率").click()
    expect_toast(page, "已更新頻率")
    expect(page.locator("#dialog")).to_contain_text("每日 2 次")
    close_dialog(page)
    expect(bottle).to_contain_text(re.compile(r"剩 (29|30) 天"))

    # 補貨 +2
    page.get_by_role("button", name="洗手乳", exact=True).click()
    restock = page.locator("#restock-form")
    restock.locator("[name=qty]").fill("2")
    restock.get_by_role("button", name="補貨").click()
    expect_toast(page, "已補貨 +2：洗手乳")
    close_dialog(page)
    expect(page.locator(".shelf")).to_contain_text("備品 3")

    # 用完並開新瓶
    bottle.click()
    page.locator("#complete-form").get_by_role("button", name="記錄用完").click()
    expect_toast(page, "已記錄用完，並開了新瓶")
    close_dialog(page)
    expect(page.locator(".shelf")).to_contain_text("備品 2")
    page.get_by_role("button", name="洗手乳", exact=True).click()
    expect(page.locator("table.history tbody tr")).to_have_count(1)
    close_dialog(page)

    # 復原上一步（用完並開新瓶）
    page.locator("#undo-btn").click()
    expect(page.locator("#dialog")).to_contain_text("即將復原：用完：洗手乳（浴室），並開新瓶")
    page.get_by_role("button", name="復原這一步").click()
    expect_toast(page, "已復原：用完：洗手乳（浴室），並開新瓶")
    expect(page.locator(".shelf")).to_contain_text("備品 3")
    page.get_by_role("button", name="洗手乳", exact=True).click()
    expect(page.locator("#dialog")).to_contain_text("還沒有用完的紀錄")


def test_error_message_shown(page):
    expect = sync_api.expect
    page.locator("#add-item-btn").click()
    form = page.locator("#add-item-form")
    form.locator("[name=name]").fill("重複測試")
    form.locator("[name=rate]").fill("1")
    form.get_by_role("button", name="新增品項").click()
    expect_toast(page, "已新增品項")
    close_dialog(page)

    page.locator("#add-item-btn").click()
    form.locator("[name=name]").fill("重複測試")
    form.locator("[name=rate]").fill("1")
    form.get_by_role("button", name="新增品項").click()
    expect(page.locator("#toast.error")).to_contain_text("已有名為「重複測試」的品項")


def test_closed_dialog_does_not_reopen_after_slow_refresh(page):
    expect = sync_api.expect
    page.locator("#add-item-btn").click()
    form = page.locator("#add-item-form")
    form.locator("[name=name]").fill("慢速測試")
    form.locator("[name=rate]").fill("1")
    form.get_by_role("button", name="新增品項").click()
    expect_toast(page, "已新增品項")

    # 讓品項資料延遲回應，模擬操作後重新繪製期間使用者就關閉對話框
    def slow(route):
        time.sleep(0.8)
        route.continue_()

    page.route("**/api/items/*", slow)
    page.locator("#restock-form").get_by_role("button", name="補貨").click()
    page.get_by_role("button", name="關閉").click()
    expect_toast(page, "已補貨 +1：慢速測試")
    page.wait_for_timeout(1500)
    expect(page.locator("#dialog")).not_to_be_visible()
