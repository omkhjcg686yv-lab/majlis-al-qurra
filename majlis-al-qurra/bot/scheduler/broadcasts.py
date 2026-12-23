"""عامل إرسال الحملات الإعلانية في الخلفية دون إبطاء البوت."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Broadcast, User

logger = logging.getLogger(__name__)

POLL_INTERVAL = 5
SEND_DELAY = 0.05
BATCH_COMMIT = 25

PHOTO_EXTS = (".jpg", ".jpeg", ".png", ".webp")
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".m4v")


def _audience_filter(audience: str, now: datetime):
    if audience == "active7":
        return User.last_active_at >= now - timedelta(days=7)
    if audience == "new7":
        return User.joined_at >= now - timedelta(days=7)
    if audience == "inactive30":
        return User.last_active_at < now - timedelta(days=30)
    return None


def _parse_hhmm_marker(broadcast: Broadcast) -> bool:
    return broadcast.status == "pending"


async def _deliver(bot: Bot, chat_id: int, bc: Broadcast) -> None:
    text = bc.text or ""
    media = bc.media_url
    if not media:
        await bot.send_message(chat_id, text)
        return
    lower = media.lower().split("?")[0]
    caption = text if len(text) <= 1024 else None
    if lower.endswith(PHOTO_EXTS):
        try:
            await bot.send_photo(chat_id, photo=media, caption=caption)
        except Exception:
            if caption is None:
                await bot.send_message(chat_id, text)
            raise
    elif lower.endswith(VIDEO_EXTS):
        try:
            await bot.send_video(chat_id, video=media, caption=caption)
        except Exception:
            if caption is None:
                await bot.send_message(chat_id, text)
            raise
    else:
        await bot.send_message(chat_id, f"{text}\n\n{media}")
    if caption is None:
        await bot.send_message(chat_id, text)


async def process_broadcast(bot: Bot, session_factory, broadcast_id: int) -> None:
    async with session_factory() as session:
        bc = await session.get(Broadcast, broadcast_id)
        if bc is None:
            return
        bc.status = "sending"
        now = datetime.now(timezone.utc)
        stmt = select(User.id).where(User.is_banned.is_(False), User.deleted_at.is_(None))
        cond = _audience_filter(bc.audience, now)
        if cond is not None:
            stmt = stmt.where(cond)
        user_ids = list((await session.execute(stmt)).scalars().all())
        bc.total = len(user_ids)
        bc.sent = 0
        bc.failed = 0
        await session.commit()

        pending_commit = 0
        for uid in user_ids:
            try:
                await _deliver(bot, uid, bc)
                bc.sent += 1
            except Exception as exc:
                logger.info("Broadcast %s to %s failed: %s", broadcast_id, uid, exc)
                bc.failed += 1
            pending_commit += 1
            if pending_commit >= BATCH_COMMIT:
                await session.commit()
                pending_commit = 0
            await asyncio.sleep(SEND_DELAY)
        bc.status = "done"
        await session.commit()


async def broadcast_loop(bot: Bot, session_factory) -> None:
    while True:
        try:
            async with session_factory() as session:
                pending = (
                    await session.execute(
                        select(Broadcast.id).where(Broadcast.status == "pending").order_by(Broadcast.id)
                    )
                ).scalars().all()
            for bid in pending:
                try:
                    await process_broadcast(bot, session_factory, bid)
                except Exception:
                    logger.exception("Broadcast %s failed", bid)
                    async with session_factory() as session:
                        await session.execute(
                            update(Broadcast).where(Broadcast.id == bid).values(status="failed")
                        )
                        await session.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Broadcast loop iteration failed")
        await asyncio.sleep(POLL_INTERVAL)
