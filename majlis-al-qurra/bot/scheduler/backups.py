"""تصدير ليلي للبيانات: قاعدة البيانات ونتايج الامتحانات خارج الحاوية.

القرص داخل Railway مؤقت، فأي deploy يبدأ بقرص فاضٍ. التصدير الليلي يرسل حزمة
إلى المالك على تيليجرام، فتبقى نسخة من نتايج اليوم السابق حتى لو حصل deploy
في النهار. الحزمة أيضًا متاحة للقراءة من /api/backup بالسرّ نفسه.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Bot
from aiogram.types import FSInputFile

from bot.config.settings import get_settings
from bot.services.db_backup import create_archive, prune_archives

logger = logging.getLogger(__name__)

DEFAULT_HOUR = 23
DEFAULT_MINUTE = 30
KEEP = 7

_state: dict[str, object] = {
    "last_attempt_at": None,
    "last_success_at": None,
    "last_name": None,
    "last_size": None,
    "last_error": None,
    "next_run_at": None,
    "delivered_to_owner": None,
}


def status() -> dict:
    """حالة التصدير كما تُقرأ من /health: وقت المحاولة والنجاح وآخر خطأ."""
    return dict(_state)


def _tz() -> ZoneInfo | timezone:
    """توقيت التصدير: القاهرة صريحًا، لا توقيت البوت العام.

    default_timezone الافتراضي في الإعدادات هو Asia/Riyadh، ولو استُخدم هنا
    يُحسب ٢٣:٣٠ بتوقيت الرياض أي ٢٢:٣٠ بالقاهرة، فيفوت موعد التصدير اليومي.
    """
    name = (os.getenv("BACKUP_TZ") or "Africa/Cairo").strip()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def backup_hour() -> int:
    try:
        hour = int(os.getenv("BACKUP_HOUR") or DEFAULT_HOUR)
    except ValueError:
        return DEFAULT_HOUR
    return hour if 0 <= hour <= 23 else DEFAULT_HOUR


def backup_minute() -> int:
    try:
        minute = int(os.getenv("BACKUP_MINUTE") or DEFAULT_MINUTE)
    except ValueError:
        return DEFAULT_MINUTE
    return minute if 0 <= minute <= 59 else DEFAULT_MINUTE


def next_run(now: datetime, hour: int, minute: int, tz) -> datetime:
    """أقرب وقت لاحق للتصدير بتوقيت البوت، لا وقت فات."""
    local = now.astimezone(tz)
    candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local:
        candidate = candidate + timedelta(days=1)
    return candidate


async def export_once(
    bot: Bot | None = None, owner_id: int | None = None, deliver: bool = True
) -> Path:
    """ينشئ الحزمة، يرسلها للمالك إن أمكن، ويبقي آخر النسخ فقط.

    كل خطوة تُسجَّل، وتُحفظ حالتها في _state لتُقرأ من /health — فلا يمرّ
    فشل صامت مرة أخرى.
    """
    _state["last_attempt_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        path = await create_archive()
    except Exception as exc:  # noqa: BLE001 - الخطأ يُسجَّل ويُعاد رفعه
        _state["last_error"] = f"archive: {exc}"
        logger.exception("backup archive could not be built")
        raise
    prune_archives(KEEP)
    size = path.stat().st_size
    _state.update(
        {
            "last_name": path.name,
            "last_size": size,
            "last_success_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "last_error": None,
        }
    )
    logger.info("backup archive ready: %s (%s bytes)", path.name, size)
    target = owner_id or getattr(get_settings(), "owner_id", 0)
    if not deliver:
        _state["delivered_to_owner"] = False
        return path
    if bot is None or not target or target <= 0:
        _state["delivered_to_owner"] = False
        _state["last_error"] = "no owner id for delivery"
        logger.warning("backup archive not delivered: owner id is missing")
        return path
    size_kb = max(1, size // 1024)
    try:
        await bot.send_document(
            target,
            FSInputFile(path, filename=path.name),
            caption=(
                "💾 <b>نسخة بيانات البوت</b>\n"
                f"{path.name} — {size_kb} كيلوبايت\n"
                "تحتوي قاعدة البيانات ونتايج الامتحانات حتى هذه اللحظة."
            ),
        )
        _state["delivered_to_owner"] = True
        logger.info("backup archive sent to the owner (%s kb)", size_kb)
    except Exception as exc:  # noqa: BLE001 - فشل الإرسال لا يلغي النسخة
        _state["delivered_to_owner"] = False
        _state["last_error"] = f"telegram: {exc}"
        logger.warning("could not send the backup archive to the owner: %s", exc)
    return path


async def backup_loop(bot: Bot) -> None:
    """عامل دائم: تصدير عند الإقلاع إن لزم، ثم تصدير يومي في الموعد.

    التصدير عند الإقلاع لا يُرسَل للمالك؛ غايته أن توجد حزمة جاهزة بعد كل
    deploy وأن تظهر الحالة في /health فورًا.
    """
    try:
        await export_once(bot, deliver=False)
        logger.info("startup export done; status=%s", status())
    except Exception:  # noqa: BLE001 - فشل التصدير لا يوقف البوت
        logger.exception("startup export failed")
    while True:
        now = datetime.now(timezone.utc)
        target = next_run(now, backup_hour(), backup_minute(), _tz())
        delay = max(30.0, (target - now).total_seconds())
        _state["next_run_at"] = target.astimezone(timezone.utc).isoformat(timespec="seconds")
        logger.info(
            "next data export at %s local (%s UTC), in %s seconds",
            target.isoformat(timespec="minutes"),
            _state["next_run_at"],
            int(delay),
        )
        await asyncio.sleep(delay)
        try:
            await export_once(bot)
        except Exception:  # noqa: BLE001 - التصدير الفاشل لا يوقف البوت
            logger.exception("nightly data export failed")
        await asyncio.sleep(90)
