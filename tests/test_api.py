import httpx
import pytest

from cyclekeep.api.main import create_app
from cyclekeep.config import Settings
from cyclekeep.db.models import Base
from cyclekeep.db.session import create_engine, create_sessionmaker


@pytest.fixture
async def client(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'api.db').as_posix()}"
    engine = create_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    settings = Settings(_env_file=None, db_url=url, allowed_user_ids="42")
    app = create_app(settings, create_sessionmaker(engine))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await engine.dispose()


async def create(client, **kw):
    body = {"name": "洗手乳", "default_daily_rate": 3, "stock_qty": 2, "est_days": 30}
    body.update(kw)
    r = await client.post("/api/items", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def test_index_and_static(client):
    r = await client.get("/")
    assert r.status_code == 200
    assert "CycleKeep" in r.text
    assert (await client.get("/static/app.js")).status_code == 200


async def test_full_flow(client):
    item = await create(client)
    assert item["baseline_source"] == "INITIAL"
    assert item["initial_est_days"] == 30

    r = await client.post("/api/cycles", json={"item_id": item["id"], "location": "浴室", "start_date": "2026-01-01"})
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["stock_qty"] == 1
    cycle = data["cycles"][0]
    assert cycle["location"] == "浴室"
    assert cycle["has_prediction"]

    r = await client.post(f"/api/cycles/{cycle['id']}/rate", json={"weekly": 7})
    assert r.json()["cycles"][0]["current_rate"] == 1

    r = await client.post(f"/api/items/{item['id']}/restock", json={"qty": 3})
    assert r.json()["stock_qty"] == 4

    r = await client.post(f"/api/cycles/{cycle['id']}/complete", json={"open_new": True})
    data = r.json()
    assert data["baseline_source"] == "HISTORY"
    assert len(data["history"]) == 1
    assert len(data["cycles"]) == 1
    assert data["stock_qty"] == 3

    dash = (await client.get("/api/dashboard")).json()
    assert "用罄" in dash["undo"]["summary"]

    r = await client.post("/api/undo", json={"action_id": dash["undo"]["action_id"]})
    assert r.status_code == 200
    assert "補貨" in r.json()["next"]["summary"]
    after = (await client.get(f"/api/items/{item['id']}")).json()
    assert after["history"] == []
    assert after["stock_qty"] == 4


async def test_errors_are_readable(client):
    item = await create(client)
    r = await client.post("/api/items", json={"name": "洗手乳", "default_daily_rate": 1})
    assert r.status_code == 409
    assert "已有名為" in r.json()["detail"]

    assert (await client.get("/api/items/999")).status_code == 404

    r = await client.post("/api/cycles", json={"item_id": item["id"], "start_date": "2999-01-01"})
    assert r.status_code == 422
    assert "不可晚於今天" in r.json()["detail"]

    r = await client.post(f"/api/items/{item['id']}/stock", json={"qty": 2})
    assert r.status_code == 422


async def test_rate_requires_exactly_one(client):
    item = await create(client)
    cycle = (await client.post("/api/cycles", json={"item_id": item["id"]})).json()["cycles"][0]
    r = await client.post(f"/api/cycles/{cycle['id']}/rate", json={})
    assert r.status_code == 422
    r = await client.post(f"/api/cycles/{cycle['id']}/rate", json={"daily_rate": 1, "weekly": 7})
    assert r.status_code == 422


async def test_update_and_archive(client):
    item = await create(client)
    r = await client.patch(f"/api/items/{item['id']}", json={"name": "洗碗精", "est_days": None})
    data = r.json()
    assert data["name"] == "洗碗精"
    assert data["initial_est_days"] is None

    r = await client.post(f"/api/items/{item['id']}/archive", json={"archived": True})
    assert r.json()["is_archived"]
    assert (await client.get("/api/dashboard")).json()["items"] == []
    assert len((await client.get("/api/dashboard?include_archived=true")).json()["items"]) == 1


async def test_failed_request_does_not_commit(client):
    item = await create(client)
    # 已有使用中的週期時再開同地點應失敗，且不得留下扣庫存等部分變更
    await client.post("/api/cycles", json={"item_id": item["id"], "location": "浴室"})
    r = await client.post("/api/cycles", json={"item_id": item["id"], "location": "浴室"})
    assert r.status_code == 409
    assert (await client.get(f"/api/items/{item['id']}")).json()["stock_qty"] == 1
