from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.models import Base

# Async engine with configurable echo and pool settings.
# For async SQLite (aiosqlite), pool_size / max_overflow / pool_recycle
# are not applicable (StaticPool is used internally), but we set
# pool_pre_ping for robustness on any backend.
engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DB_ECHO,
    future=True,
    pool_pre_ping=True,
)

# セッションファクトリー
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False
)


async def init_db():
    """DB初期化（テーブル作成）"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def close_db():
    """DB接続クローズ"""
    await engine.dispose()


@asynccontextmanager
async def get_session():
    """セッション取得（contextmanager）"""
    async with AsyncSessionLocal() as session:
        yield session
