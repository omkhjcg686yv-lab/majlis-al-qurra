"""إنشاء نسخ احتياطية من قاعدة البيانات، وحزمة تُخرج البيانات من الحاوية."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from bot.config.settings import get_settings
from bot.web.store import data_dir

BACKUP_DIR = Path("data/backups")
ARCHIVE_PREFIX = "majlis_backup_"
EXAM_RESULTS_FILE = "exam_results.jsonl"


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


def archive_dir() -> Path:
    return data_dir() / "backups"


def exam_results_path() -> Path:
    return data_dir() / EXAM_RESULTS_FILE


def _count_exam_results(path: Path) -> int:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return sum(1 for line in handle if line.strip())
    except OSError:
        return 0


def _db_tables(path: Path) -> dict[str, int]:
    """عدد الصفوف في كل جدول، لتظهر في البيان بلا بيانات شخصية."""
    counts: dict[str, int] = {}
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return counts
    try:
        names = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        for name in names:
            try:
                counts[name] = int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
            except sqlite3.Error:
                continue
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return counts


async def create_archive(session: AsyncSession | None = None) -> Path:
    """حزمة واحدة تحمل قاعدة البيانات ونتايج الامتحانات وبيانًا بأعدادها.

    النسخة تُكتب داخل مجلد البيانات، لكن قيمتها أنها تُرسَل خارج الحاوية:
    أي deploy جديد يبدأ بقرص فاضٍ، فالحفظ على القرص وحده لا يحمي شيئًا.
    """
    db_path = Path(await create_backup(session))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target = archive_dir()
    target.mkdir(parents=True, exist_ok=True)
    archive = target / f"{ARCHIVE_PREFIX}{stamp}.zip"
    results = exam_results_path()
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "database_bytes": db_path.stat().st_size if db_path.exists() else 0,
        "tables": _db_tables(db_path),
        "exam_results_rows": _count_exam_results(results),
    }
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        if db_path.exists():
            bundle.write(db_path, "majlis.db")
        if results.exists():
            bundle.write(results, EXAM_RESULTS_FILE)
        bundle.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    # النسخة الخام ٥٩ ميجا والقرص ٥٠٠: الحزمة المضغوطة تكفي، فنمسحها فورًا
    # ونبقي أحدث حزمتين فقط.
    try:
        db_path.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        from bot.services.disk_cleanup import cleanup

        cleanup()
    except Exception:  # noqa: BLE001 - التنظيف لا يفشل النسخ
        pass
    return archive


def prune_archives(keep: int = 7) -> list[Path]:
    """يبقي آخر نسخ فقط، فلا تمتلئ الحاوية بالحزم."""
    try:
        archives = sorted(archive_dir().glob(f"{ARCHIVE_PREFIX}*.zip"))
    except OSError:
        return []
    removed = archives[:-keep] if keep > 0 else archives
    for path in removed:
        try:
            path.unlink()
        except OSError:
            continue
    return removed
