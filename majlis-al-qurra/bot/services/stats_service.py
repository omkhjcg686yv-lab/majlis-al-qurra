"""تسجيل الأحداث والإحصائيات."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import (
    AIConversation,
    Favorite,
    Khatma,
    TasbihCounter,
    User,
    UserEvent,
)


async def record_event(session: AsyncSession, user_id: int, event: str, detail: str | None = None) -> None:
    session.add(UserEvent(user_id=user_id, event=event, detail=detail))


async def count_users(session: AsyncSession) -> dict:
    now = datetime.now(timezone.utc)
    total = (await session.execute(select(func.count(User.id)).where(User.deleted_at.is_(None)))).scalar_one()
    banned = (await session.execute(select(func.count(User.id)).where(User.is_banned.is_(True)))).scalar_one()
    new_today = (
        await session.execute(
            select(func.count(User.id)).where(User.joined_at >= now - timedelta(days=1))
        )
    ).scalar_one()
    new_week = (
        await session.execute(
            select(func.count(User.id)).where(User.joined_at >= now - timedelta(days=7))
        )
    ).scalar_one()
    active_7d = (
        await session.execute(
            select(func.count(User.id)).where(User.last_active_at >= now - timedelta(days=7))
        )
    ).scalar_one()
    active_1d = (
        await session.execute(
            select(func.count(User.id)).where(User.last_active_at >= now - timedelta(days=1))
        )
    ).scalar_one()
    inactive_30d = (
        await session.execute(
            select(func.count(User.id)).where(User.last_active_at < now - timedelta(days=30))
        )
    ).scalar_one()
    return {
        "total": total,
        "banned": banned,
        "new_today": new_today,
        "new_week": new_week,
        "active_24h": active_1d,
        "active_7d": active_7d,
        "inactive_30d": inactive_30d,
    }


async def events_summary(session: AsyncSession, days: int = 7) -> dict:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    total_events = (
        await session.execute(select(func.count(UserEvent.id)).where(UserEvent.created_at >= since))
    ).scalar_one()
    top_sections = (
        await session.execute(
            select(UserEvent.event, func.count(UserEvent.id).label("c"))
            .where(UserEvent.created_at >= since)
            .group_by(UserEvent.event)
            .order_by(func.count(UserEvent.id).desc())
            .limit(8)
        )
    ).all()
    top_reciters = (
        await session.execute(
            select(UserEvent.detail, func.count(UserEvent.id).label("c"))
            .where(UserEvent.event == "listen", UserEvent.detail.is_not(None), UserEvent.created_at >= since)
            .group_by(UserEvent.detail)
            .order_by(func.count(UserEvent.id).desc())
            .limit(5)
        )
    ).all()
    active_users = (
        await session.execute(
            select(func.count(func.distinct(UserEvent.user_id))).where(UserEvent.created_at >= since)
        )
    ).scalar_one()
    return {
        "total_events": total_events,
        "active_users": active_users,
        "top_sections": [(row[0], row[1]) for row in top_sections],
        "top_reciters": [(row[0], row[1]) for row in top_reciters],
    }


async def extra_counts(session: AsyncSession) -> dict:
    favorites = (await session.execute(select(func.count(Favorite.id)))).scalar_one()
    khatmas = (await session.execute(select(func.count(Khatma.id)))).scalar_one()
    active_khatmas = (
        await session.execute(select(func.count(Khatma.id)).where(Khatma.is_active.is_(True)))
    ).scalar_one()
    tasbih_total = (await session.execute(select(func.coalesce(func.sum(TasbihCounter.total_count), 0)))).scalar_one()
    ai_convs = (await session.execute(select(func.count(AIConversation.id)))).scalar_one()
    return {
        "favorites": favorites,
        "khatmas": khatmas,
        "active_khatmas": active_khatmas,
        "tasbih_total": int(tasbih_total or 0),
        "ai_conversations": ai_convs,
    }
