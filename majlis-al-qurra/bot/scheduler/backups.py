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


def _tz() -> ZoneInfo | timezone:
    name = (getattr(get_settings(), "default_timezone", "") or "Africa/Cairo").strip()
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


async def export_once(bot: Bot | None = None, owner_id: int | None = None) -> Path:
    """ينشئ الحزمة، يرسلها للمالك إن أمكن، ويبقي آخر النسخ فقط."""
    path = await create_archive()
    prune_archives(KEEP)
    target = owner_id or getattr(get_settings(), "owner_id", 0)
    if bot is not None and target and target > 0:
        size_kb = max(1, path.stat().st_size // 1024)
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
        except Exception as exc:  # noqa: BLE001 - فشل الإرسال لا يلغي النسخة
            logger.warning("could not send the backup archive to the owner: %s", exc)
    logger.info("backup archive ready: %s", path)
    return path


async def backup_loop(bot: Bot) -> None:
    """عامل دائم: ينام حتى وقت التصدير ثم ينفّذ، ويعيد الحساب كل يوم."""
    while True:
        now = datetime.now(timezone.utc)
        target = next_run(now, backup_hour(), backup_minute(), _tz())
        delay = max(30.0, (target - now).total_seconds())
        logger.info("next data export at %s", target.isoformat(timespec="minutes"))
        await asyncio.sleep(delay)
        try:
            await export_once(bot)
        except Exception:  # noqa: BLE001 - التصدير الفاشل لا يوقف البوت
            logger.exception("nightly data export failed")
        await asyncio.sleep(90)
