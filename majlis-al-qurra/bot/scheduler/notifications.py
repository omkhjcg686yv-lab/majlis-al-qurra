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
from bot.scheduler import boot
from bot.services import daily_question, prayer_service, wird_service
from bot.services.http import HttpError

logger = logging.getLogger(__name__)

CHECK_INTERVAL = 60

MORNING_TARGET = time(7, 0)
EVENING_TARGET = time(18, 0)
NIGHT_TARGET = time(21, 30)
DAILY_QUESTION_TARGET = time(12, 0)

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


def _due_now(target: time, local_now: datetime) -> bool:
    """حان وقت التذكير الآن، ولم يكن وقته قد فات قبل إقلاع البوت."""
    slot_start = local_now.replace(
        hour=target.hour, minute=target.minute, second=0, microsecond=0
    )
    if boot.slot_is_catchup(slot_start, local_now.astimezone(timezone.utc)):
        return False
    return local_now >= slot_start


def _parse_hhmm(raw: str | None) -> time | None:
    if not raw or ":" not in raw:
        return None
    try:
        hh, mm = raw.split(":", 1)
        return time(int(hh), int(mm))
    except (ValueError, TypeError):
        return None


# ── كابح التكرار ──
# أي تذكير من النوع نفسه لا يُعاد قبل انقضاء هذه المدة، حتى لو ضاع مؤشر اليوم
# (إعادة تشغيل، قاعدة بيانات جديدة، استعلام فاشل). النوع الواحد مرة كل 6 ساعات
# كافية لليومي، وتنبيهات الصلاة لا تفصلها أقل من 20 دقيقة.
NOTIF_MIN_GAP = timedelta(hours=6)
PRAYER_MIN_GAP = timedelta(minutes=20)


def _last_mark(settings: dict, key: str) -> datetime | None:
    raw = (settings.get("notif_last") or {}).get(key)
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _recently_sent(settings: dict, key: str, now_utc: datetime, gap: timedelta) -> bool:
    last = _last_mark(settings, key)
    return last is not None and (now_utc - last) < gap


def _mark(settings: dict, key: str, now_utc: datetime) -> None:
    log = dict(settings.get("notif_last") or {})
    log[key] = now_utc.isoformat()
    settings["notif_last"] = log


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
    settings = dict(user.settings_json or {})

    async def claim(key: str, gap: timedelta) -> bool:
        """يحجز الإرسال ويحفظه في القاعدة *قبل* الإرسال.

        الحفظ الفوري هو نقطة الأمان: أي خطأ لاحق (استعلام مواقيت فاشل، شبكة،
        انهيار) لن يُعيد الرسالة في الدقيقة التالية.
        """
        if _recently_sent(settings, key, now_utc, gap):
            return False
        _mark(settings, key, now_utc)
        user.settings_json = dict(settings)
        await session.commit()
        return True

    if user.notifications_enabled:
        if (
            user.notif_morning
            and user.last_sent_morning != local_date
            and _due_now(MORNING_TARGET, local_now)
            and await claim("morning", NOTIF_MIN_GAP)
        ):
            user.last_sent_morning = local_date
            await session.commit()
            await _send_safe(bot, user.id, MORNING_TEXT, _kb("m:adhkar", "🌙 فتح الأذكار"))

        if (
            user.notif_evening
            and user.last_sent_evening != local_date
            and _due_now(EVENING_TARGET, local_now)
            and await claim("evening", NOTIF_MIN_GAP)
        ):
            user.last_sent_evening = local_date
            await session.commit()
            await _send_safe(bot, user.id, EVENING_TEXT, _kb("m:adhkar", "🌙 فتح الأذكار"))

        wird_time = _parse_hhmm(user.wird_reminder_time) or time(17, 0)
        if user.notif_wird and user.last_sent_wird != local_date and _due_now(wird_time, local_now):
            wird = (
                await session.execute(
                    select(DailyWird).where(DailyWird.user_id == user.id, DailyWird.day == local_date)
                )
            ).scalars().first()
            done = wird.pages_done if wird else 0
            target = wird.pages_target if wird else user.wird_pages_target
            if done >= target:
                user.last_sent_wird = local_date
                await session.commit()
            elif await claim("wird", NOTIF_MIN_GAP):
                user.last_sent_wird = local_date
                await session.commit()
                streak = await wird_service.streak(session, user.id, local_date)
                streak_line = f"\n🔥 سلسلتك: {streak} يوم متواصل — لا تكسرها اليوم." if streak else ""
                await _send_safe(
                    bot,
                    user.id,
                    f"📖 <b>تذكير الورد اليومي</b>\n\n"
                    f"أنجزت {done} من {target} صفحة اليوم.\n"
                    f"بقي {max(0, target - done)} صفحة — اجعل لنفسك وردًا من كتاب الله اليوم."
                    f"{streak_line}",
                    _kb("ad:wird", "📿 وردي اليومي"),
                )

        if (
            user.notif_night
            and user.last_sent_night != local_date
            and _due_now(NIGHT_TARGET, local_now)
            and await claim("night", NOTIF_MIN_GAP)
        ):
            user.last_sent_night = local_date
            await session.commit()
            await _send_safe(bot, user.id, NIGHT_TEXT, _kb("m:adhkar", "🌙 فتح الأذكار"))

        if settings.get("notif_daily_question", True) is not False and _due_now(
            DAILY_QUESTION_TARGET, local_now
        ):
            if await claim("daily_q", NOTIF_MIN_GAP):
                answered = await daily_question.answer_for(session, user.id, local_date)
                if answered is None:
                    question = daily_question.question_for(local_date)
                    cfg = await daily_question.settings(session)
                    reward = f" (إجابة صحيحة بـ {cfg['points']} نقاط)" if cfg["points"] else ""
                    await _send_safe(
                        bot,
                        user.id,
                        f"❓ <b>سؤال اليوم</b>\n\n"
                        f"{html.escape(question['prompt'])}\n\n"
                        f"عندك محاولة واحدة اليوم{reward}.",
                        _kb("x:daily", "❓ أجب الآن"),
                    )

    if user.notif_prayer:
        try:
            data = await prayer_service.fetch_timings(
                user.city, user.country, user.calc_method, tz.key
            )
        except Exception as exc:  # noqa: BLE001 - أي فشل في المواقيت لا يعطّل بقية الإشعارات
            logger.warning("Prayer timings unavailable for user %s: %s", user.id, exc)
            data = None
        if data:
            timings = data.get("timings") or {}
            for key in ["Fajr", "Dhuhr", "Asr", "Maghrib", "Isha"]:
                raw = timings.get(key)
                if not raw:
                    continue
                try:
                    hh, mm = map(int, raw.split(":")[:2])
                except (ValueError, AttributeError):
                    continue
                prayer_dt = local_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                marker = f"{local_date.isoformat()}:{key}"
                if settings.get("last_prayer_notified") == marker:
                    continue
                delta = (local_now - prayer_dt).total_seconds()
                if 0 <= delta < 300 and await claim(f"prayer:{key}", PRAYER_MIN_GAP):
                    settings["last_prayer_notified"] = marker
                    user.settings_json = dict(settings)
                    await session.commit()
                    label = prayer_service.PRAYER_LABELS[key]
                    await _send_safe(
                        bot,
                        user.id,
                        f"🕌 <b>حان وقت صلاة {label}</b>\n\nاللهم اجعلها صلاة مقبولة.",
                        _kb("m:prayer", "🕌 مواقيت الصلاة"),
                    )
                    break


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
