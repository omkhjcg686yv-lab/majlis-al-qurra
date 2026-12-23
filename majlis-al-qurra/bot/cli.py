"""أدوات سطر الأوامر: تهيئة قاعدة البيانات، التهيئة الأولية للمحتوى، الحالة، النسخ الاحتياطي."""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from sqlalchemy import func, select

from bot.config.settings import get_settings
from bot.database.db import close_db, get_session_factory, init_db
from bot.database.models import (
    Book,
    Dhikr,
    DhikrCategory,
    Hadith,
    HaramMedia,
    Reciter,
    User,
)
from bot.services.db_backup import create_backup
from bot.services.hadith_import import import_kutub_tisaa
from bot.services.seed_service import seed_all


async def cmd_initdb() -> None:
    await init_db()
    print("✅ Database schema created.")
    await close_db()


async def cmd_seed() -> None:
    await init_db()
    async with get_session_factory()() as session:
        counts = await seed_all(session)
    print("✅ Seed completed:", counts)
    await close_db()


async def cmd_import_hadith() -> None:
    await init_db()
    async with get_session_factory()() as session:
        stats = await import_kutub_tisaa(session)
    print("✅ Kutub al-Tisaa import completed:", stats)
    await close_db()


async def cmd_status() -> None:
    settings = get_settings()
    masked_token = "set" if settings.bot_token else "NOT SET"
    print("Majlis Al-Qurra — status")
    print(f"  BOT_TOKEN:       {masked_token}")
    print(f"  OWNER_ID:        {settings.owner_id if settings.owner_id > 0 else 'NOT SET'}")
    print(f"  DATABASE:        {'PostgreSQL' if settings.is_postgres else 'SQLite'}")
    print(f"  OPENAI_API_KEY:  {'set' if settings.openai_api_key else 'NOT SET'}")
    print(f"  WEBHOOK:         {'enabled' if settings.webhook_enabled else 'disabled (polling)'}")
    print(f"  RATE LIMIT:      {settings.rate_limit_per_minute}/min")
    await init_db()
    async with get_session_factory()() as session:
        for label, model in [
            ("users", User), ("reciters", Reciter), ("dhikr_categories", DhikrCategory),
            ("adhkar", Dhikr), ("hadith", Hadith), ("books", Book), ("haram_media", HaramMedia),
        ]:
            count = (await session.execute(select(func.count(model.id)))).scalar_one()
            print(f"  {label:16s} {count}")
    await close_db()


async def cmd_backup() -> None:
    path = await create_backup()
    print(f"✅ Backup created: {path}")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(prog="python -m bot.cli", description="Majlis Al-Qurra CLI")
    parser.add_argument("command", choices=["initdb", "seed", "import_hadith", "status", "backup"])
    args = parser.parse_args()
    handlers = {
        "initdb": cmd_initdb,
        "seed": cmd_seed,
        "import_hadith": cmd_import_hadith,
        "status": cmd_status,
        "backup": cmd_backup,
    }
    try:
        asyncio.run(handlers[args.command]())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
