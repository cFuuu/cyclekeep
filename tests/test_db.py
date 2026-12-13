from datetime import UTC, datetime, timedelta, timezone

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from cyclekeep.db.migrate import alembic_config, upgrade_to_head
from cyclekeep.db.models import Base, Cycle, CycleStatus, Item

EXPECTED_TABLES = {"items", "cycles", "usage_rate_logs", "stock_logs", "user_settings", "action_logs"}


def test_migration_upgrade_and_downgrade(tmp_path):
    db_file = tmp_path / "m.db"
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    upgrade_to_head(url)
    sync = create_sync_engine(f"sqlite:///{db_file.as_posix()}")
    assert EXPECTED_TABLES <= set(inspect(sync).get_table_names())

    # 遷移結果須與 models 完全一致（避免改了 model 忘記產生 migration）
    with sync.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diff == []

    command.downgrade(alembic_config(url), "base")
    assert set(inspect(sync).get_table_names()) - {"alembic_version"} == set()
    sync.dispose()


async def _item(session) -> Item:
    item = Item(owner_id=1, name="洗手乳", default_daily_rate=3)
    session.add(item)
    await session.flush()
    return item


async def test_datetime_roundtrip_is_utc_aware(session):
    item = await _item(session)
    taipei = timezone(timedelta(hours=8))
    start = datetime(2026, 1, 1, 8, 0, tzinfo=taipei)
    cycle = Cycle(item_id=item.id, location="浴室", start_at=start)
    session.add(cycle)
    await session.commit()
    session.expunge_all()
    loaded = await session.get(Cycle, cycle.id)
    assert loaded.start_at == datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    assert loaded.start_at.tzinfo is not None


async def test_naive_datetime_rejected(session):
    item = await _item(session)
    session.add(Cycle(item_id=item.id, start_at=datetime(2026, 1, 1)))
    with pytest.raises(Exception, match="不含時區"):
        await session.flush()


async def test_only_one_active_cycle_per_item_location(session):
    item = await _item(session)
    now = datetime.now(UTC)
    session.add(Cycle(item_id=item.id, location="浴室", start_at=now))
    session.add(Cycle(item_id=item.id, location="浴室", start_at=now, status=CycleStatus.COMPLETED))
    session.add(Cycle(item_id=item.id, location="廚房", start_at=now))
    await session.flush()
    session.add(Cycle(item_id=item.id, location="浴室", start_at=now))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_item_name_unique_per_owner(session):
    await _item(session)
    session.add(Item(owner_id=2, name="洗手乳", default_daily_rate=1))
    await session.flush()
    session.add(Item(owner_id=1, name="洗手乳", default_daily_rate=1))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_foreign_keys_enforced(session):
    session.add(Cycle(item_id=999, start_at=datetime.now(UTC)))
    with pytest.raises(IntegrityError):
        await session.flush()
