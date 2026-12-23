"""سطر الرعاية الوحيد في البوت.

قواعد صارمة مقصودة:
- مكانه الوحيد أسفل القائمة الرئيسية، ولا يدخل أبدًا في نص قرآن أو صفحة مصحف
  أو أذكار أو حديث أو مواقيت صلاة.
- لا يُدفع إلى المستخدم كرسالة من تلقاء نفسه؛ يظهر فقط عند فتحه القائمة.
- سطر واحد لكل فتح، وليس لنفس المستخدم أكثر من سطر كل نصف ساعة، ولا نفس
  الإعلان له مرتين في نصف يوم.
"""
from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Ad, AdEvent, AppSetting

AD_LABEL = "🤝 رعاية"
MIN_INTERVAL_MINUTES = 30
SAME_AD_HOURS = 12
MAX_TEXT = 200
MAX_URL = 300


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    """SQLite يعيد التواريخ بلا منطقة زمنية، فنعتبرها UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


async def ads_enabled(session: AsyncSession) -> bool:
    row = await session.get(AppSetting, "ads_enabled")
    if row and isinstance(row.value, dict):
        return bool(row.value.get("enabled", False))
    return False


async def set_ads_enabled(session: AsyncSession, enabled: bool) -> None:
    row = await session.get(AppSetting, "ads_enabled")
    if row is None:
        session.add(AppSetting(key="ads_enabled", value={"enabled": enabled}))
    else:
        row.value = {"enabled": enabled}


async def ensure_default(session: AsyncSession) -> None:
    """يفعّل المفتاح مرة واحدة إن لم يكن موجودًا.

    آمن لأن pick_ad لا يعيد شيئًا قبل أن يضيف المالك إعلانًا فعليًا.
    """
    row = await session.get(AppSetting, "ads_enabled")
    if row is None:
        session.add(AppSetting(key="ads_enabled", value={"enabled": True}))


async def pick_ad(session: AsyncSession, user_id: int) -> Ad | None:
    """الإعلان الذي يُعرض الآن لهذا المستخدم، أو None."""
    if not await ads_enabled(session):
        return None
    now = _now()
    last_seen = (
        await session.execute(
            select(AdEvent.created_at)
            .where(AdEvent.user_id == user_id, AdEvent.kind == "impression")
            .order_by(AdEvent.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if last_seen is not None and _aware(last_seen) > now - timedelta(minutes=MIN_INTERVAL_MINUTES):
        return None
    recent_ids = set(
        (
            await session.execute(
                select(AdEvent.ad_id).where(
                    AdEvent.user_id == user_id,
                    AdEvent.kind == "impression",
                    AdEvent.created_at > now - timedelta(hours=SAME_AD_HOURS),
                )
            )
        ).scalars().all()
    )
    stmt = select(Ad).where(Ad.is_active.is_(True))
    if recent_ids:
        stmt = stmt.where(Ad.id.notin_(recent_ids))
    stmt = stmt.order_by(Ad.last_shown_at.asc().nullsfirst(), Ad.id)
    return (await session.execute(stmt.limit(1))).scalar_one_or_none()


async def record_impression(session: AsyncSession, ad: Ad, user_id: int) -> None:
    ad.impressions = (ad.impressions or 0) + 1
    ad.last_shown_at = _now()
    session.add(AdEvent(ad_id=ad.id, user_id=user_id, kind="impression"))
    await session.flush()


async def record_click(session: AsyncSession, ad: Ad, user_id: int) -> None:
    ad.clicks = (ad.clicks or 0) + 1
    session.add(AdEvent(ad_id=ad.id, user_id=user_id, kind="click"))
    await session.flush()


def ad_line(ad: Ad) -> str:
    return f"{AD_LABEL} · {html.escape(ad.text)}"


def with_ad_button(markup: InlineKeyboardMarkup, ad: Ad) -> InlineKeyboardMarkup:
    if not ad.url:
        return markup
    return InlineKeyboardMarkup(
        inline_keyboard=[
            *markup.inline_keyboard,
            [InlineKeyboardButton(text="🔗 زيارة الراعي", callback_data=f"ad:go:{ad.id}")],
        ]
    )
