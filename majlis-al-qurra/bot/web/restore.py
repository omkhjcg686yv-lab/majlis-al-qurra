"""استرجاع نسخة احتياطية بأمان: تُستقبل الحزمة الآن وتُطبَّق عند الإقلاع التالي.

لماذا لا نستبدل الملف فورًا؟ لأن قاعدة SQLite مفتوحة على المحرك أثناء الخدمة،
واستبدال ملفها تحت اتصالات قائمة يُفسدها. فالحزمة تُخزَّن مؤقتًا
(`pending-restore.zip`) وتُطبَّق قبل `init_db()` في التشغيل التالي، مع نسخة أمان
من القاعدة الحالية قبل أي استبدال. ولو فشل أي شيء يبقى الوضع كما هو.
"""
from __future__ import annotations

import io
import logging
import os
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from bot.config.settings import get_settings
from bot.services.db_backup import EXAM_RESULTS_FILE, _db_tables, archive_dir
from bot.web.store import data_dir

logger = logging.getLogger(__name__)

PENDING_NAME = "pending-restore.zip"
DB_MEMBER = "majlis.db"
MAX_ARCHIVE_BYTES = 25 * 1024 * 1024


def pending_path() -> Path:
    return data_dir() / PENDING_NAME


def db_path() -> Path:
    """مسار ملف SQLite من DATABASE_URL (sqlite+aiosqlite:////data/majlis.db)."""
    url = get_settings().database_url
    if not url.startswith("sqlite"):
        raise RuntimeError("الاسترجاع المدعوم هنا لقواعد SQLite فقط.")
    path = url.split("///", 1)[-1]
    if not path or path == ":memory:":
        raise RuntimeError("DATABASE_URL لا يشير إلى ملف.")
    return Path(path)


def validate_archive(data: bytes) -> list[str]:
    """يتحقق أن الحزمة zip سليمة وفيها قاعدة بيانات، ويرجع أسماء أعضائها."""
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("archive size")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as bundle:
            names = bundle.namelist()
            if DB_MEMBER not in names:
                raise ValueError("archive has no majlis.db")
            bad = [n for n in names if n.startswith("/") or ".." in Path(n).parts]
            if bad:
                raise ValueError("unsafe archive member")
            info = bundle.getinfo(DB_MEMBER)
            if info.file_size < 1024:
                raise ValueError("database too small")
            return names
    except zipfile.BadZipFile as exc:
        raise ValueError("not a zip") from exc


def stage(data: bytes, *, force: bool = False) -> dict:
    """يخزّن الحزمة للتطبيق عند الإقلاع التالي."""
    names = validate_archive(data)
    target = pending_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and not force:
        raise FileExistsError("a restore is already staged")
    tmp = target.with_suffix(".part")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    logger.warning("backup staged for restore: %s bytes, members=%s", len(data), names)
    return {"staged": True, "bytes": len(data), "members": names}


def apply_pending_restore() -> dict:
    """يُطبَّق في الإقلاع قبل فتح قاعدة البيانات. لا يرفع استثناءً للخارج."""
    target = pending_path()
    if not target.exists():
        return {"applied": False}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    try:
        live = db_path()
        live.parent.mkdir(parents=True, exist_ok=True)
        safety_dir = archive_dir()
        safety_dir.mkdir(parents=True, exist_ok=True)
        if live.exists():
            shutil.copy2(live, safety_dir / f"pre_restore_{stamp}.db")
        with zipfile.ZipFile(target) as bundle:
            names = bundle.namelist()
            tmp = live.with_suffix(live.suffix + ".incoming")
            with bundle.open(DB_MEMBER) as src, tmp.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            os.replace(tmp, live)
            restored_results = False
            if EXAM_RESULTS_FILE in names:
                results = data_dir() / EXAM_RESULTS_FILE
                if results.exists():
                    shutil.copy2(results, results.with_suffix(".jsonl.bak"))
                with bundle.open(EXAM_RESULTS_FILE) as src, results.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                restored_results = True
        target.unlink(missing_ok=True)
        summary = {
            "applied": True,
            "database": str(live),
            "tables": _db_tables(live),
            "exam_results_restored": restored_results,
            "safety_copy": f"pre_restore_{stamp}.db",
        }
        logger.warning("backup restored at startup: %s", summary)
        return summary
    except Exception:  # noqa: BLE001 - الوضع الحالي يبقى كما هو، والحزمة تبقى للتشخيص
        logger.exception("pending restore failed; keeping the current database")
        return {"applied": False, "error": "restore_failed"}
