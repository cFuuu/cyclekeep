import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from cyclekeep.db.models import Base
from cyclekeep.db.session import create_engine, create_sessionmaker


@pytest.fixture
async def session() -> AsyncSession:
    # 每個測試使用獨立的 in-memory SQLite
    engine = create_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = create_sessionmaker(engine)
    async with maker() as s:
        yield s
    await engine.dispose()
