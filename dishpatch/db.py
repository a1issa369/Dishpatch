"""Async database engine and session factory."""
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .config import settings
from .models import Base

engine = create_async_engine(settings.database_url)
Session = async_sessionmaker(engine, expire_on_commit=False)


async def init_db() -> None:
    """Create tables if they don't exist. (Swap for Alembic migrations once the schema settles.)"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
