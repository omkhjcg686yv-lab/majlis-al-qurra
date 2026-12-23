"""اتصال قاعدة البيانات وإنشاء الجداول."""
from __future__ import annotations

import os
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from bot.config.settings import get_settings
from bot.database.models import Base

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _ensure_dir(url: str) -> None:
    if url.startswith("sqlite"):
        # sqlite+aiosqlite:///./data/majlis.db
        path = url.split("///", 1)[-1]
        if path and path != ":memory:":
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        _ensure_dir(settings.database_url)
        kwargs: dict = {"pool_pre_ping": True}
        if settings.is_postgres:
            kwargs.update(pool_size=10, max_overflow=20)
        _engine = create_async_engine(settings.database_url, **kwargs)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(), expire_on_commit=False, class_=AsyncSession
        )
    return _session_factory


async def init_db() -> None:
    engine = get_engine()
    settings = get_settings()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # ترقية خفيفة لقاعدة قائمة: إضافة عمود صورة الفيديو إن لم يكن موجودًا
        if settings.is_postgres:
            result = await conn.exec_driver_sql(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'haram_media'"
            )
            cols = {row[0] for row in result}
        else:
            result = await conn.exec_driver_sql("PRAGMA table_info(haram_media)")
            cols = {row[1] for row in result}
        if "thumbnail_url" not in cols:
            await conn.exec_driver_sql(
                "ALTER TABLE haram_media ADD COLUMN thumbnail_url VARCHAR(1000)"
            )


async def close_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


async def get_session() -> AsyncIterator[AsyncSession]:
    async with get_session_factory()() as session:
        yield session
