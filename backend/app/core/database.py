"""Configure DEVMIND_TEST_MODE and TEST_DATABASE_URL before importing this module."""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_database_url, get_settings

settings = get_settings()
database_url = get_database_url(settings)

engine = create_async_engine(
    database_url,
    pool_pre_ping=True,
)
SessionFactory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionFactory() as session:
        yield session
