"""عامل نشر القنوات: كل دقيقة يفحص القنوات المستحقة وينشر فيها من مكتبة البوت.

النشر مش تذكير شخصي، فلا نُلغي دورة فاتت: إن كان الوقت حان والقناة مفعّلة،
يُنشر. أما الأعطال (البوت مش أدمن، صلاحية مقفولة، تيليجرام رفض) فتُسجَّل،
ويوصل للمالك تنبيه واحد عند تغيّر سبب العطل فقط، لا كل دقيقة.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from aiogram import Bot
from sqlalchemy import select

from bot.config.settings import get_settings
from bot.database.models import ChannelFeed
from bot.services import channel_service

logger = logging.getLogger(__name__)

POLL_INTERVAL = 60
POST_GAP = 1.5  # ثانية بين منشورين في نفس القناة: تيليجرام يحدّد سرعة النشر


async def _notify_owner(bot: Bot, feed: ChannelFeed, reason: str) -> None:
    owner_id = get_settings().owner_id or feed.owner_id
    if not owner_id:
        return
    text = (
        f"⚠️ <b>نشر القناة متوقف: {feed.title or feed.chat_id}</b>\n\n"
        f"{reason}\n\n"
        "افتح لوحة المالك ← 📣 القنوات، وافحص الصلاحيات."
    )
    try:
        await bot.send_message(owner_id, text)
    except Exception:  # noqa: BLE001 - تنبيه فاشل لا يوقف العامل
        logger.warning("could not notify owner about channel %s", feed.chat_id)


async def run_once(bot: Bot, session_factory, now: datetime | None = None) -> list[tuple[ChannelFeed, dict]]:
    """دورة واحدة: ينشر في كل قناة مستحقة. تُستدعى من العامل ومن الاختبارات."""
    moment = now or datetime.now(timezone.utc)
    results: list[tuple[ChannelFeed, dict]] = []
    async with session_factory() as session:
        feeds = list(
            (
                await session.execute(
                    select(ChannelFeed).where(ChannelFeed.is_active.is_(True))
                )
            ).scalars().all()
        )
        for feed in feeds:
            if not channel_service.is_due(feed, moment):
                continue
            previous_error = feed.last_error or ""
            try:
                result = await channel_service.publish_now(bot, session, feed)
            except Exception as exc:  # noqa: BLE001 - عطل قناة لا يوقف بقية القنوات
                logger.exception("publishing to %s failed", feed.chat_id)
                feed.last_error = f"خطأ غير متوقع: {exc}"[:255]
                await session.commit()
                result = {"ok": False, "published": [], "error": feed.last_error}
            results.append((feed, result))
            error = (result.get("error") or "").strip()
            if not result.get("ok") and error and error != previous_error:
                await _notify_owner(bot, feed, error)
            if result.get("published"):
                logger.info(
                    "published %s post(s) to %s", len(result["published"]), feed.chat_id
                )
            await asyncio.sleep(POST_GAP)
    return results


async def channel_loop(bot: Bot, session_factory) -> None:
    """العامل الدائم: يبدأ مع البوت ويعمل ما دام البوت يعمل."""
    await asyncio.sleep(20)  # نترك البذور والإقلاع يكتملان قبل أول دورة
    while True:
        try:
            await run_once(bot, session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - أي خطأ يُسجَّل والدورة التالية تكمل
            logger.exception("channel loop iteration failed")
        await asyncio.sleep(POLL_INTERVAL)
