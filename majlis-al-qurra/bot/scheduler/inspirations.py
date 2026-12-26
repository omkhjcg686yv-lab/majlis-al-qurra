"""رسائل دورية كل 4 ساعات: آية قرآنية، دعاء، ذكر، حديث — مع هدوء ليلي من 10 م إلى 8 ص."""
from __future__ import annotations

import asyncio
import html
import logging
import random
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.extras import HISN_DUAS, SHORT_DUAS
from bot.content.surahs import SURAH_BY_NUMBER
from bot.database.models import Dhikr, Hadith, User
from bot.services import quran_service
from bot.services.http import HttpError

logger = logging.getLogger(__name__)

CHECK_INTERVAL = 60

# أوقات الإرسال بتوقيت المستخدم: 8 ص، 12 ظ، 4 ع، 8 م — لا إرسال من 10 م حتى 8 ص.
SLOT_HOURS = (8, 12, 16, 20)
QUIET_START_HOUR = 22
QUIET_END_HOUR = 8
KINDS = ("ayah", "dua", "dhikr", "hadith")

# كابح التكرار: لا تُرسل رسالة دورية ثانية قبل انقضاء هذه المدة، حتى لو ضاع
# مؤشر الفترة (إعادة تشغيل، قاعدة بيانات جديدة، تعارض كتابة). الفترات المعلنة
# 8/12/16/20 تفصلها 4 ساعات بالضبط، فهذا الحد لا يقطع أي فترة مشروعة.
PERIODIC_MIN_GAP = timedelta(hours=4)


def _parse_utc(raw) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# آيات مختارة مشهورة (سورة، آية)
AYAH_REFS: list[tuple[int, int]] = [
    (2, 255), (2, 286), (2, 152), (2, 186), (2, 216), (2, 222),
    (3, 8), (3, 139), (3, 159), (3, 173),
    (7, 23), (12, 101), (13, 28), (14, 7), (14, 40),
    (16, 18), (16, 97), (17, 80), (20, 114), (21, 87),
    (23, 118), (25, 74), (26, 83), (27, 19), (28, 24),
    (33, 41), (39, 53), (40, 60), (41, 30), (59, 22),
    (59, 23), (65, 3), (94, 5), (94, 6), (112, 1),
]


def _safe_tz(tz_name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name or "Asia/Riyadh")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Asia/Riyadh")


def current_slot(local_now: datetime) -> tuple[str, int] | None:
    """يعيد (معرّف الفترة، الساعة) إن كنا في وقت إرسال مسموح، وإلا None."""
    if local_now.hour < QUIET_END_HOUR or local_now.hour >= QUIET_START_HOUR:
        return None
    due = [h for h in SLOT_HOURS if h <= local_now.hour]
    if not due:
        return None
    hour = due[-1]
    return f"{local_now.date().isoformat()}:{hour:02d}", hour


def kind_for_slot(local_now: datetime, hour: int) -> str:
    index = (local_now.date().toordinal() * len(SLOT_HOURS) + SLOT_HOURS.index(hour)) % len(KINDS)
    return KINDS[index]


def _kb(callback_data: str, label: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=callback_data)]]
    )


async def build_ayah() -> tuple[str, InlineKeyboardMarkup] | None:
    surah_no, ayah_no = random.choice(AYAH_REFS)
    try:
        verse = await quran_service.get_ayah(surah_no, ayah_no)
    except HttpError:
        verse = None
    except Exception:  # noqa: BLE001
        logger.exception("Failed to fetch periodic ayah")
        verse = None
    if not verse:
        return None
    surah = SURAH_BY_NUMBER.get(surah_no)
    surah_name = surah.name if surah else str(surah_no)
    text = (
        "🕌 <b>آية قرآنية</b>\n\n"
        f"﴿{html.escape(verse['text'])}﴾\n\n"
        f"📖 سورة {html.escape(surah_name)} — الآية {ayah_no}"
    )
    return text, _kb("m:quran", "📖 فتح قسم القرآن")


def build_dua() -> tuple[str, InlineKeyboardMarkup]:
    item = random.choice(SHORT_DUAS + HISN_DUAS)
    text = "🤲 <b>دعاء</b>\n\n"
    if item.get("title"):
        text += f"<b>{html.escape(item['title'])}</b>\n"
    text += f"«{html.escape(item['text'])}»"
    if item.get("source"):
        text += f"\n\n📚 {html.escape(item['source'])}"
    return text, _kb("x:shortduas:0", "🤲 المزيد من الأدعية")


async def build_dhikr(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup] | None:
    rows = (await session.execute(select(Dhikr).where(Dhikr.is_active.is_(True)))).scalars().all()
    if not rows:
        return None
    item = random.choice(rows)
    text = f"📿 <b>ذكر</b>\n\n«{html.escape(item.text)}»"
    if item.repeat_count and item.repeat_count > 1:
        text += f"\n\n🔁 يُقال {item.repeat_count} مرات"
    if item.source:
        text += f"\n📚 {html.escape(item.source)}"
    return text, _kb("m:adhkar", "🌙 فتح الأذكار")


async def build_hadith(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup] | None:
    # المكتبة تحتوي أكثر من 40 ألف حديث: نختار صفًا واحدًا بالإزاحة بدل تحميل الجدول
    total = (
        await session.execute(select(func.count(Hadith.id)).where(Hadith.is_active.is_(True)))
    ).scalar_one()
    if not total:
        return None
    item = (
        await session.execute(
            select(Hadith)
            .where(Hadith.is_active.is_(True))
            .order_by(Hadith.id)
            .offset(random.randrange(total))
            .limit(1)
        )
    ).scalars().first()
    if item is None:
        return None
    text = f"📜 <b>حديث شريف</b>\n\n«{html.escape(item.text)}»"
    if item.narrator:
        text += f"\n\n👤 {html.escape(item.narrator)}"
    if item.source:
        text += f"\n📚 {html.escape(item.source)}"
    if item.grade:
        text += f" — {html.escape(item.grade)}"
    return text, _kb("m:hadith", "📜 فتح الحديث الشريف")


async def build_message(session: AsyncSession, kind: str) -> tuple[str, InlineKeyboardMarkup] | None:
    if kind == "ayah":
        msg = await build_ayah()
        if msg:
            return msg
        return build_dua()
    if kind == "dua":
        return build_dua()
    if kind == "dhikr":
        msg = await build_dhikr(session)
        return msg or build_dua()
    if kind == "hadith":
        msg = await build_hadith(session)
        return msg or build_dua()
    return build_dua()


async def _send_safe(bot: Bot, chat_id: int, text: str, reply_markup=None) -> bool:
    try:
        await bot.send_message(chat_id, text, reply_markup=reply_markup)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to send periodic message to %s: %s", chat_id, exc)
        return False


async def check_user(bot: Bot, session: AsyncSession, user: User, now_utc: datetime) -> None:
    if not user.notifications_enabled:
        return
    settings = dict(user.settings_json or {})
    if settings.get("periodic_messages", True) is False:
        return
    local_now = now_utc.astimezone(_safe_tz(user.timezone))
    slot = current_slot(local_now)
    if slot is None:
        return
    marker, hour = slot
    if settings.get("periodic_last_slot") == marker:
        return

    # فترة بدأت قبل الإقلاع: تُستهلك بلا إرسال، فلا يبدو النشر سبامًا
    from bot.scheduler import boot

    slot_start = local_now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if boot.slot_is_catchup(slot_start, now_utc):
        settings["periodic_last_slot"] = marker
        user.settings_json = dict(settings)
        await session.commit()
        return

    # كابح صارم: مهما قررت الفترات، لا رسالة ثانية قبل 4 ساعات
    last_sent = _parse_utc(settings.get("periodic_last_sent_utc"))
    if last_sent is not None and (now_utc - last_sent) < PERIODIC_MIN_GAP:
        # نستهلك الفترة بلا إرسال كي لا يُعاد الفحص كل دقيقة
        settings["periodic_last_slot"] = marker
        user.settings_json = dict(settings)
        await session.commit()
        return

    kind = kind_for_slot(local_now, hour)
    msg = await build_message(session, kind)
    if msg is None:
        return
    text, markup = msg
    # نسجّل الفترة ووقت الإرسال ونحفظهما *قبل* الإرسال: انهيار أو إعادة تشغيل
    # بعد الإرسال لا يسبب تكرارًا، وفشل الإرسال لا يعيد المحاولة كل دقيقة.
    settings["periodic_last_slot"] = marker
    settings["periodic_last_sent_utc"] = now_utc.isoformat()
    user.settings_json = dict(settings)
    await session.commit()
    await _send_safe(bot, user.id, text, markup)


async def run_inspirations_once(bot: Bot, session_factory) -> None:
    now_utc = datetime.now(timezone.utc)
    async with session_factory() as session:
        users = (
            await session.execute(
                select(User).where(
                    User.is_banned.is_(False),
                    User.notifications_enabled.is_(True),
                    User.deleted_at.is_(None),
                )
            )
        ).scalars().all()
        for user in users:
            try:
                await check_user(bot, session, user, now_utc)
            except Exception:
                logger.exception("Periodic message check failed for user %s", user.id)


async def inspiration_loop(bot: Bot, session_factory) -> None:
    while True:
        try:
            await run_inspirations_once(bot, session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Inspiration loop iteration failed")
        await asyncio.sleep(CHECK_INTERVAL)
