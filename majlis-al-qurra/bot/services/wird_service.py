"""سلسلة الورد اليومي ونقاط إتمامه.

السلسلة تُحسب من سجلات ``daily_wird`` نفسها، فلا حقل جديد ولا ترحيل بيانات:
اليوم يُعدّ منجزًا إذا بلغ ``pages_done`` هدفه. ويوم لم يُنجز بعد لا يكسر
السلسلة قبل انقضائه، كي لا تظهر مكسورة في أول النهار.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import AppSetting, DailyWird, PointsEntry, User
from bot.services import points_service

LOOKBACK_DAYS = 400
DEFAULT_WIRD_POINTS = 5
SETTING_KEY = "wird"


async def settings(session: AsyncSession) -> dict:
    """إعدادات نقاط الورد، ويمكن للمالك تغييرها من AppSetting["wird"]."""
    row = await session.get(AppSetting, SETTING_KEY)
    points = DEFAULT_WIRD_POINTS
    if row and isinstance(row.value, dict):
        value = row.value.get("points")
        if isinstance(value, int) and value >= 0:
            points = value
    return {"points": points}


def is_done(row: DailyWird) -> bool:
    return row.pages_done >= max(1, row.pages_target)


async def _completed_days(session: AsyncSession, user_id: int, today: date) -> set[date]:
    rows = (
        await session.execute(
            select(DailyWird).where(
                DailyWird.user_id == user_id,
                DailyWird.day >= today - timedelta(days=LOOKBACK_DAYS),
                DailyWird.day <= today,
            )
        )
    ).scalars().all()
    return {row.day for row in rows if is_done(row)}


def _run_ending_at(days: set[date], end: date) -> int:
    count = 0
    cursor = end
    while cursor in days:
        count += 1
        cursor -= timedelta(days=1)
    return count


async def streak(session: AsyncSession, user_id: int, today: date) -> int:
    """عدد الأيام المتصلة المنتهية باليوم (أو بالأمس إن لم يُنجز اليوم بعد)."""
    days = await _completed_days(session, user_id, today)
    if today in days:
        return _run_ending_at(days, today)
    return _run_ending_at(days, today - timedelta(days=1))


async def best_streak(session: AsyncSession, user_id: int, today: date) -> int:
    days = sorted(await _completed_days(session, user_id, today))
    best = run = 0
    previous: date | None = None
    for day in days:
        run = run + 1 if previous is not None and day - previous == timedelta(days=1) else 1
        best = max(best, run)
        previous = day
    return best


async def awarded_today(session: AsyncSession, user_id: int, day: date) -> bool:
    found = (
        await session.execute(
            select(PointsEntry.id).where(
                PointsEntry.user_id == user_id,
                PointsEntry.reason == "wird",
                PointsEntry.note == day.isoformat(),
            )
        )
    ).scalar_one_or_none()
    return found is not None


async def award_if_complete(session: AsyncSession, user: User, wird: DailyWird) -> int:
    """يمنح نقاط الورد مرة واحدة في اليوم عند بلوغ الهدف، ويعيد الممنوح."""
    if not is_done(wird):
        return 0
    if await awarded_today(session, user.id, wird.day):
        return 0
    cfg = await settings(session)
    if cfg["points"] <= 0:
        return 0
    await points_service.add(
        session, user.id, cfg["points"], "wird", note=wird.day.isoformat()
    )
    return cfg["points"]
