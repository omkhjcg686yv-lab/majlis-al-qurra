"""عامل الإشعارات المجدولة: أذكار الصباح والمساء، الورد اليومي، أذكار النوم، وتنبيهات الصلاة."""
from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import DailyWird, User
from bot.services import prayer_service
from bot.services.http import HttpError

logger = logging.getLogger(__name__)

CHECK_INTERVAL = 60

MORNING_TARGET = time(7, 0)
EVENING_TARGET = time(18, 0)
NIGHT_TARGET = time(21, 30)

MORNING_TEXT = (
    "🌅 <b>أذكار الصباح</b>\n\n"
    "«أَصْبَحْنَا وَأَصْبَحَ الْمُلْكُ لِلَّهِ، وَالْحَمْدُ لِلَّهِ، "
    "لَا إِلَهَ إِلَّا اللَّهُ وَحْدَهُ لَا شَرِيكَ لَهُ، لَهُ الْمُلْكُ وَلَهُ الْحَمْدُ وَهُوَ عَلَى كُلِّ شَيْءٍ قَدِيرٌ»\n\n"
    "ابدأ يومك بالأذكار واكتسب بركة الصباح."
)
EVENING_TEXT = (
    "🌆 <b>أذكار المساء</b>\n\n"
    "«أَمْسَيْنَا وَأَمْسَى الْمُلْكُ لِلَّهِ، وَالْحَمْدُ لِلَّهِ، "
    "لَا إِلَهَ إِلَّا اللَّهُ وَحْدَهُ لَا شَرِيكَ لَهُ، لَهُ الْمُلْكُ وَلَهُ الْحَمْدُ وَهُوَ عَلَى كُلِّ شَيْءٍ قَدِيرٌ»\n\n"
    "احفظ لسانك وقلبك بأذكار المساء."
)
NIGHT_TEXT = (
    "🌙 <b>أذكار النوم</b>\n\n"
    "قبل أن تنام: توضّأ، واقرأ آية الكرسي، وسورة الإخلاص والمعوذتين، "
    "وقل: «بِاسْمِكَ اللَّهُمَّ أَمُوتُ وَأَحْيَا».\n\n"
    "نم على ذكر، واختم يومك بما يحب الله."
)


def _kb(section_cb: str, label: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=section_cb)]]
    )


def _safe_tz(tz_name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name or "Asia/Riyadh")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Asia/Riyadh")


def _parse_hhmm(raw: str | None) -> time | None:
    if not raw or ":" not in raw:
        return None
    try:
        hh, mm = raw.split(":", 1)
        return time(int(hh), int(mm))
    except (ValueError, TypeError):
        return None


async def _send_safe(bot: Bot, chat_id: int, text: str, reply_markup=None) -> bool:
    try:
        await bot.send_message(chat_id, text, reply_markup=reply_markup)
        return True
    except Exception as exc:
        logger.warning("Failed to send scheduled message to %s: %s", chat_id, exc)
        return False


async def check_user(
    bot: Bot,
    session: AsyncSession,
    user: User,
    now_utc: datetime,
) -> None:
    tz = _safe_tz(user.timezone)
    local_now = now_utc.astimezone(tz)
    local_date = local_now.date()
    changed = False

    if user.notifications_enabled:
        if user.notif_morning and user.last_sent_morning != local_date and local_now.time() >= MORNING_TARGET:
            if await _send_safe(bot, user.id, MORNING_TEXT, _kb("m:adhkar", "🌙 فتح الأذكار")):
                user.last_sent_morning = local_date
                changed = True
        if user.notif_evening and user.last_sent_evening != local_date and local_now.time() >= EVENING_TARGET:
            if await _send_safe(bot, user.id, EVENING_TEXT, _kb("m:adhkar", "🌙 فتح الأذكار")):
                user.last_sent_evening = local_date
                changed = True
        wird_time = _parse_hhmm(user.wird_reminder_time) or time(17, 0)
        if user.notif_wird and user.last_sent_wird != local_date and local_now.time() >= wird_time:
            wird = (
                await session.execute(
                    select(DailyWird).where(DailyWird.user_id == user.id, DailyWird.day == local_date)
                )
            ).scalar_one_or_none()
            done = wird.pages_done if wird else 0
            target = wird.pages_target if wird else user.wird_pages_target
            if done >= target:
                user.last_sent_wird = local_date
                changed = True
            elif await _send_safe(
                bot,
                user.id,
                f"📖 <b>تذكير الورد اليومي</b>\n\n"
                f"أنجزت {done} من {target} صفحة اليوم.\n"
                f"بقي {max(0, target - done)} صفحة — اجعل لنفسك وردًا من كتاب الله اليوم.",
                _kb("ad:wird", "📿 وردي اليومي"),
            ):
                user.last_sent_wird = local_date
                changed = True
        if user.notif_night and user.last_sent_night != local_date and local_now.time() >= NIGHT_TARGET:
            if await _send_safe(bot, user.id, NIGHT_TEXT, _kb("m:adhkar", "🌙 فتح الأذكار")):
                user.last_sent_night = local_date
                changed = True

    if user.notif_prayer:
        settings = dict(user.settings_json or {})
        notified_key = settings.get("last_prayer_notified", "")
        try:
            data = await prayer_service.fetch_timings(user.city, user.country, user.calc_method, user.timezone)
        except HttpError:
            data = None
        if data:
            timings = data.get("timings") or {}
            for key in ["Fajr", "Dhuhr", "Asr", "Maghrib", "Isha"]:
                raw = timings.get(key)
                if not raw:
                    continue
                try:
                    hh, mm = map(int, raw.split(":")[:2])
                except ValueError:
                    continue
                prayer_dt = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                marker = f"{local_date.isoformat()}:{key}"
                if notified_key == marker:
                    continue
                delta = (local_now - prayer_dt).total_seconds()
                if 0 <= delta < 300:
                    label = prayer_service.PRAYER_LABELS[key]
                    if await _send_safe(
                        bot,
                        user.id,
                        f"🕌 <b>حان وقت صلاة {label}</b>\n\nاللهم اجعلها صلاة مقبولة.",
                        _kb("m:prayer", "🕌 مواقيت الصلاة"),
                    ):
                        settings["last_prayer_notified"] = marker
                        user.settings_json = settings
                        changed = True
                    break

    if changed:
        await session.commit()


async def run_notifications_once(bot: Bot, session_factory) -> None:
    now_utc = datetime.now(timezone.utc)
    async with session_factory() as session:
        users = (
            await session.execute(
                select(User).where(
                    User.is_banned.is_(False),
                    User.notifications_enabled.is_(True),
                )
            )
        ).scalars().all()
        for user in users:
            try:
                await check_user(bot, session, user, now_utc)
            except Exception:
                logger.exception("Notification check failed for user %s", user.id)


async def notification_loop(bot: Bot, session_factory) -> None:
    while True:
        try:
            await run_notifications_once(bot, session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Notification loop iteration failed")
        await asyncio.sleep(CHECK_INTERVAL)
