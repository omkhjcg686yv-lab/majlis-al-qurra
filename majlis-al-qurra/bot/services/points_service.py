"""اقتصاد النقاط: دفتر حركات، لا عدّاد يُعدَّل في مكانه.

كل رصيد = مجموع الحركات، فيمكن شرح أي رصيد متنازع عليه: من أين جاءت كل نقطة
وفي أي وقت.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import PointsEntry, ResearchDoc, User

# القيم الافتراضية، ويمكن للمالك تغييرها من AppSetting["research"]
DEFAULTS = {
    "file_cost": 60,
    "referral_reward": 30,
    "daily_limit": 3,
    "max_topic": 160,
    "default_pages": 5,
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def settings(session: AsyncSession) -> dict:
    from bot.database.models import AppSetting

    row = await session.get(AppSetting, "research")
    values = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        for key, value in row.value.items():
            if key in values and isinstance(value, int) and value >= 0:
                values[key] = value
    return values


async def balance(session: AsyncSession, user_id: int) -> int:
    total = (
        await session.execute(
            select(func.coalesce(func.sum(PointsEntry.delta), 0)).where(
                PointsEntry.user_id == user_id
            )
        )
    ).scalar_one()
    return int(total)


async def add(
    session: AsyncSession,
    user_id: int,
    delta: int,
    reason: str,
    *,
    ref_id: int | None = None,
    note: str | None = None,
) -> PointsEntry:
    entry = PointsEntry(
        user_id=user_id, delta=int(delta), reason=reason, ref_id=ref_id, note=note
    )
    session.add(entry)
    await session.flush()
    return entry


async def spend(session: AsyncSession, user_id: int, amount: int, reason: str, **kwargs) -> bool:
    """يخصم فقط إن كان الرصيد يكفي. يعيد False إن لم يكفِ."""
    if amount <= 0:
        return True
    if await balance(session, user_id) < amount:
        return False
    await add(session, user_id, -amount, reason, **kwargs)
    return True


async def docs_today(session: AsyncSession, user_id: int) -> int:
    start = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    return int(
        (
            await session.execute(
                select(func.count(ResearchDoc.id)).where(
                    ResearchDoc.user_id == user_id,
                    ResearchDoc.status == "ok",
                    ResearchDoc.created_at >= start,
                )
            )
        ).scalar_one()
    )


async def referral_count(session: AsyncSession, user_id: int) -> int:
    return int(
        (
            await session.execute(
                select(func.count(PointsEntry.id)).where(
                    PointsEntry.user_id == user_id, PointsEntry.reason == "referral"
                )
            )
        ).scalar_one()
    )


async def credit_referral(
    session: AsyncSession, inviter_id: int, new_user: User
) -> bool:
    """يمنح المُحيل نقاطه مرة واحدة، ولا يمنحها لمستخدم قديم ولا لنفسه."""
    if inviter_id == new_user.id:
        return False
    if new_user.referred_by is not None:
        return False
    # مستخدم قديم ضغط رابط دعوة لاحقًا: لا نقاط
    joined = new_user.joined_at
    if joined.tzinfo is None:
        joined = joined.replace(tzinfo=timezone.utc)
    if _now() - joined > timedelta(minutes=10):
        return False
    inviter = await session.get(User, inviter_id)
    if inviter is None or inviter.is_banned:
        return False
    already = (
        await session.execute(
            select(PointsEntry.id).where(
                PointsEntry.user_id == inviter_id,
                PointsEntry.reason == "referral",
                PointsEntry.ref_id == new_user.id,
            )
        )
    ).scalar_one_or_none()
    if already is not None:
        return False
    cfg = await settings(session)
    new_user.referred_by = inviter_id
    await add(
        session, inviter_id, cfg["referral_reward"], "referral", ref_id=new_user.id
    )
    return True


async def top_inviters(session: AsyncSession, limit: int = 5) -> list[tuple[int, int]]:
    rows = (
        await session.execute(
            select(PointsEntry.user_id, func.count(PointsEntry.id))
            .where(PointsEntry.reason == "referral")
            .group_by(PointsEntry.user_id)
            .order_by(func.count(PointsEntry.id).desc())
            .limit(limit)
        )
    ).all()
    return [(int(uid), int(cnt)) for uid, cnt in rows]


async def outstanding(session: AsyncSession) -> int:
    """مجموع أرصدة كل المستخدمين = النقاط القائمة التي لم تُصرف."""
    total = (
        await session.execute(select(func.coalesce(func.sum(PointsEntry.delta), 0)))
    ).scalar_one()
    return int(total)


async def share_link(bot, user_id: int) -> str:
    """رابط دعوة المستخدم: يفتح البوت بمعرّف المُحيل."""
    try:
        me = await bot.me()
        username = me.username
    except Exception:  # noqa: BLE001 - اسم البوت احتياطي عند فشل الاستعلام
        username = "MajlisAlQurraBot"
    return f"https://t.me/{username}?start=ref_{user_id}"
