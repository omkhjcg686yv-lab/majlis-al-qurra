"""تنظيف مجلد البيانات عند الإقلاع: القرص الصغير (٥٠٠ ميجا) يمتلئ بالنسخ.

قاعدة البيانات ٥٩ ميجا، وكل نسخة أمان أو نسخة خام تلتهم جزءًا من القرص حتى
تتوقف الكتابة تمامًا («database or disk is full»). التنظيف هنا لا يحتاج مساحة
(الحذف لا يحتاج)، ولذلك يعمل حتى والقرص ممتلئ.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from bot.web.store import data_dir

logger = logging.getLogger(__name__)

KEEP_ARCHIVES = 2                 # أحدث حزمتين مضغوطتين فقط
MAX_ARCHIVE_BYTES = 30 * 1024 * 1024
TEMP_SUFFIXES = (".tmp", ".part", ".incoming", ".partial")
STALE_SECONDS = 3600              # ملفات مؤقتة أقدم من ساعة تُحذف


def _age(path: Path) -> float:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return 0.0


def _unlink(path: Path, removed: list[str]) -> None:
    try:
        path.unlink()
        removed.append(path.name)
    except OSError:
        logger.debug("could not remove %s", path, exc_info=True)


def cleanup(keep_archives: int = KEEP_ARCHIVES) -> dict:
    """ينظّف مجلد البيانات ويرجع بيانًا بما حُذف وما تُرك."""
    root = data_dir()
    backups = root / "backups"
    removed: list[str] = []

    # ١) نسخ قاعدة خام (٥٩ ميجا للواحدة) — الحزمة المضغوطة تكفي عنها
    if backups.exists():
        for path in backups.glob("majlis_*.db"):
            _unlink(path, removed)
        # ٢) نسخ الأمان قبل الاسترجاع: الحزمة نفسها هي مصدر الرجوع
        for path in backups.glob("pre_restore_*.db"):
            _unlink(path, removed)
        # ٣) احتفظ بأحدث حزمتين فقط، وامسح أي حزمة أكبر من السقف
        archives = sorted(backups.glob("majlis_backup_*.zip"), key=_age)
        for path in archives[keep_archives:]:
            _unlink(path, removed)
        for path in archives[:keep_archives]:
            try:
                if path.stat().st_size > MAX_ARCHIVE_BYTES:
                    _unlink(path, removed)
            except OSError:
                continue

    # ٤) ملفات مؤقتة قديمة في كل مجلدات البيانات
    if root.exists():
        for path in root.rglob("*"):
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            if path.suffix in TEMP_SUFFIXES or path.name.endswith(".jsonl.bak"):
                if _age(path) > STALE_SECONDS:
                    _unlink(path, removed)

    report = {"removed": removed, "removed_count": len(removed)}
    if removed:
        logger.warning("data dir cleaned: %s files (%s)", len(removed), ", ".join(removed[:8]))
    return report


def free_bytes(path: Path | None = None) -> int:
    import shutil

    target = path or data_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(str(target)).free
    except OSError:
        return 0
