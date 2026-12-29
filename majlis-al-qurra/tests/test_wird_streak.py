"""سلسلة الورد اليومي ونقاط إتمامه."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from bot.database.models import DailyWird, PointsEntry
from bot.services import points_service, wird_service
from tests.test_flows import (  # noqa: F401
    _callback_update,
    _message_update,
    bot,
    dp,
    shared_dp,
)


def _day(offset: int = 0) -> date:
    return datetime.now(timezone.utc).date() + timedelta(days=offset)


async def _add_day(session, user_id: int, day: date, *, done: bool, target: int = 2) -> None:
    session.add(
        DailyWird(
            user_id=user_id,
            day=day,
            pages_target=target,
            pages_done=target if done else max(0, target - 1),
        )
    )
    await session.commit()


async def test_streak_counts_consecutive_days_and_tolerates_open_today(session, user):
    today = _day()
    for offset in (1, 2, 3):
        await _add_day(session, user.id, today - timedelta(days=offset), done=True)
    # اليوم لم يُنجز بعد: السلسلة محفوظة كما هي
    assert await wird_service.streak(session, user.id, today) == 3
    await _add_day(session, user.id, today, done=True)
    assert await wird_service.streak(session, user.id, today) == 4
    assert await wird_service.best_streak(session, user.id, today) == 4


async def test_gap_breaks_streak_and_best_is_kept(session, user):
    today = _day()
    for offset in (1, 2):
        await _add_day(session, user.id, today - timedelta(days=offset), done=True)
    # فجوة عند اليوم الرابع، ثم سلسلة قديمة أطول
    for offset in (5, 6, 7, 8):
        await _add_day(session, user.id, today - timedelta(days=offset), done=True)
    assert await wird_service.streak(session, user.id, today) == 2
    assert await wird_service.best_streak(session, user.id, today) == 4


async def test_unfinished_day_does_not_count(session, user):
    today = _day()
    await _add_day(session, user.id, today - timedelta(days=1), done=False)
    assert await wird_service.streak(session, user.id, today) == 0


async def test_award_once_per_day(session, user):
    today = _day()
    wird = DailyWird(user_id=user.id, day=today, pages_target=1, pages_done=1)
    session.add(wird)
    await session.commit()

    first = await wird_service.award_if_complete(session, user, wird)
    await session.commit()
    second = await wird_service.award_if_complete(session, user, wird)
    await session.commit()

    assert first == wird_service.DEFAULT_WIRD_POINTS
    assert second == 0
    assert await points_service.balance(session, user.id) == first


async def test_no_award_before_target(session, user):
    today = _day()
    wird = DailyWird(user_id=user.id, day=today, pages_target=3, pages_done=1)
    session.add(wird)
    await session.commit()
    assert await wird_service.award_if_complete(session, user, wird) == 0
    assert await points_service.balance(session, user.id) == 0


async def test_wird_screen_shows_streak_and_completes_day(dp, bot, session_factory):
    from aiogram.methods import EditMessageText

    await dp.feed_update(bot, _callback_update(8001, "ad:wird"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "سلسلتك" in edits[-1].text
    labels = [
        b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row
    ]
    assert "ad:wird:done" in labels

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "ad:wird:done"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "أتممت ورد اليوم" in edits[-1].text
    labels = [
        b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row
    ]
    assert "ad:wird:done" not in labels

    async with session_factory() as s:
        entries = (
            await s.execute(
                select(PointsEntry).where(
                    PointsEntry.user_id == 8001, PointsEntry.reason == "wird"
                )
            )
        ).scalars().all()
        wird = (
            await s.execute(select(DailyWird).where(DailyWird.user_id == 8001))
        ).scalars().all()
    assert len(entries) == 1
    assert wird and wird[0].pages_done >= wird[0].pages_target
