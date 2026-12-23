"""تعبئة الأحاديث (الكتب التسعة) في الخلفية عند الإقلاع دون تعطيل البوت."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from sqlalchemy import func, select

from bot.database.models import Hadith
from bot.services.hadith_import import default_data_dir, import_kutub_tisaa

logger = logging.getLogger(__name__)

# المكتبة تُعد مكتملة عند هذا الحد (المصدر كامل ≈ 41 ألف حديث). أقل من ذلك
# يعني استيرادًا لم يكتمل، فنُكمل الناقص عند الإقلاع التالي.
HADITH_MIN_ROWS = 30000

# مجلد دائم على وحدة التخزين إن كانت مربوطة، حتى لا يُعاد تنزيل المصدر
PERSISTENT_DATA_DIR = Path("/data/hadith_src")


def resolve_data_dir() -> Path:
    """يفضّل المسار الدائم (/data)، ويتراجع إلى مجلد التطبيق إن لم يكن قابلًا للكتابة."""
    override = os.getenv("HADITH_DATA_DIR")
    candidates = [Path(override)] if override else []
    candidates.append(PERSISTENT_DATA_DIR)
    candidates.append(default_data_dir())
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write-probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return candidate
        except OSError as exc:
            logger.info("Hadith data dir %s not writable (%s)", candidate, exc)
    return default_data_dir()


async def ensure_hadith_library(session_factory) -> dict | None:
    """يستورد الكتب التسعة إن كانت المكتبة ناقصة. لا يرفع استثناءً أبدًا."""
    try:
        async with session_factory() as session:
            count = (await session.execute(select(func.count(Hadith.id)))).scalar_one()
        if count >= HADITH_MIN_ROWS:
            logger.info("Hadith library already has %s rows; import skipped", count)
            return None
        data_dir = resolve_data_dir()
        logger.info("Hadith import starting: existing rows=%s, data_dir=%s", count, data_dir)
        async with session_factory() as session:
            stats = await import_kutub_tisaa(session, data_dir=data_dir)
        logger.info(
            "Hadith import finished: added=%s, skipped_existing=%s, books=%s",
            stats["added"],
            stats["skipped_existing"],
            stats["books"],
        )
        return stats
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - فشل الاستيراد لا يُسقط البوت
        logger.exception("Hadith import failed; continuing with the hadiths already stored")
        return None
