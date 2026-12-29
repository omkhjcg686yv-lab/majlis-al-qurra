"""سؤال اليوم: سؤال واحد للجميع في اليوم نفسه، إجابة واحدة، ونقاط مرة واحدة."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from aiogram.methods import AnswerCallbackQuery, EditMessageText
from sqlalchemy import select

from bot.database.models import DailyQuizAnswer
from bot.services import daily_question, points_service
from tests.test_flows import (  # noqa: F401
    _callback_update,
    bot,
    dp,
    shared_dp,
)


def _day(offset: int = 0) -> date:
    return datetime.now(timezone.utc).date() + timedelta(days=offset)


def test_same_question_for_the_same_day():
    day = date(2026, 12, 29)
    assert daily_question.question_for(day) == daily_question.question_for(day)


def test_question_changes_across_days():
    prompts = {
        daily_question.question_for(date(2026, 1, 1) + timedelta(days=i))["prompt"]
        for i in range(14)
    }
    assert len(prompts) >= 6


def test_question_shape():
    q = daily_question.question_for(_day())
    assert q["prompt"]
    assert 2 <= len(q["options"]) <= 4
    assert 0 <= q["answer"] < len(q["options"])


async def test_answer_once_and_points_once(session, user):
    day = _day()
    q = daily_question.question_for(day)

    row, awarded = await daily_question.record_answer(session, user, day, q["answer"])
    await session.commit()
    assert row is not None and row.correct is True
    assert awarded == daily_question.DEFAULT_POINTS

    again, again_awarded = await daily_question.record_answer(session, user, day, q["answer"])
    await session.commit()
    assert again is None and again_awarded == 0
    assert await points_service.balance(session, user.id) == daily_question.DEFAULT_POINTS


async def test_wrong_answer_gets_no_points(session, user):
    day = _day()
    q = daily_question.question_for(day)
    wrong = (q["answer"] + 1) % len(q["options"])
    row, awarded = await daily_question.record_answer(session, user, day, wrong)
    await session.commit()
    assert row is not None and row.correct is False
    assert awarded == 0
    assert await points_service.balance(session, user.id) == 0


async def test_streak_counts_consecutive_correct_days(session, user):
    today = _day()
    for offset in (1, 2, 3):
        session.add(
            DailyQuizAnswer(user_id=user.id, day=today - timedelta(days=offset), option=0, correct=True)
        )
    session.add(
        DailyQuizAnswer(user_id=user.id, day=today - timedelta(days=5), option=0, correct=False)
    )
    await session.commit()
    # اليوم لم يُجب بعد: السلسلة محفوظة
    assert await daily_question.correct_streak(session, user.id, today) == 3
    session.add(DailyQuizAnswer(user_id=user.id, day=today, option=0, correct=True))
    await session.commit()
    assert await daily_question.correct_streak(session, user.id, today) == 4
    total, correct = await daily_question.totals(session, user.id)
    assert (total, correct) == (5, 4)


async def test_handler_shows_question_and_accepts_one_answer(dp, bot, session_factory):
    await dp.feed_update(bot, _callback_update(8001, "x:daily"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "سؤال اليوم" in edits[-1].text
    labels = [
        b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row
    ]
    assert any(str(x).startswith("x:daily:a:") for x in labels if x)

    q = daily_question.question_for(_day())
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"x:daily:a:{q['answer']}"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "إجابة صحيحة" in edits[-1].text

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"x:daily:a:{q['answer']}"))
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert answers and "بالفعل" in (answers[-1].text or "")

    async with session_factory() as s:
        rows = (
            await s.execute(select(DailyQuizAnswer).where(DailyQuizAnswer.user_id == 8001))
        ).scalars().all()
    assert len(rows) == 1
