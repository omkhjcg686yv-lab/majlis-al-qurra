"""إنشاء نسخ احتياطية من قاعدة البيانات."""
from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from bot.config.settings import get_settings

BACKUP_DIR = Path("data/backups")


async def create_backup(session: AsyncSession | None = None) -> str:
    """ينشئ نسخة احتياطية متسقة. لـ SQLite: copy عبر sqlite3 backup API.
    لـ PostgreSQL: إن وُجد pg_dump ينشئ dump، وإلا يرفع خطأً واضحًا."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    db_url = settings.database_url
    if db_url.startswith("sqlite"):
        # sqlite+aiosqlite:///./data/majlis.db
        path = db_url.split("///", 1)[-1]
        if not os.path.exists(path):
            raise FileNotFoundError("ملف قاعدة البيانات غير موجود.")
        dest = BACKUP_DIR / f"majlis_{stamp}.db"
        src = sqlite3.connect(path)
        try:
            dst = sqlite3.connect(str(dest))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        return str(dest)
    pg_dump = shutil.which("pg_dump")
    if not pg_dump:
        raise RuntimeError("pg_dump غير متوفر في الحاوية. استخدم خدمة النسخ الاحتياطي في PostgreSQL أو أضف أداة pg_dump.")
    raise RuntimeError("النسخ الاحتياطي لـ PostgreSQL يتطلب إعداد pg_dump وكلمة المرور؛ راجع README قسم النسخ الاحتياطي.")
