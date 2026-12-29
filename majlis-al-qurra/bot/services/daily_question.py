"""سؤال اليوم: سؤال واحد لكل المستخدمين في اليوم نفسه، وإجابة واحدة لكل مستخدم.

السؤال مشتق من معلومات السور ببذرة ثابتة من رقم اليوم، فلا يحتاج محتوى منفصلًا
ولا قاعدة أسئلة تُدار يدويًا، ويتبدّل تلقائيًا كل يوم.
"""
from __future__ import annotations

import random
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.surahs import SURAHS
from bot.database.models import AppSetting, DailyQuizAnswer, User
from bot.services import points_service

SETTING_KEY = "daily_question"
DEFAULT_POINTS = 3
LOOKBACK_DAYS = 400


def build_questions(count: int = 5, seed: int | None = None) -> list[dict]:
    """يبني أسئلة من معلومات السور. البذرة تجعل الناتج ثابتًا لنفس اليوم."""
    rng = random.Random(seed) if seed is not None else random
    questions: list[dict] = []
    sample = rng.sample(SURAHS, min(len(SURAHS), count * 4))
    for i in range(count):
        s = sample[i]
        kind = i % 4
        if kind == 0:
            opts = {s.ayahs}
            while len(opts) < 4:
                other = rng.choice(SURAHS)
                if other.number != s.number:
                    opts.add(other.ayahs)
            values = list(opts)
            rng.shuffle(values)
            prompt = f"كم عدد آيات سورة {s.name}؟"
            correct = s.ayahs
            options = [f"{v} آية" for v in values]
            answer = options.index(f"{correct} آية")
        elif kind == 1:
            pool = rng.sample([x for x in SURAHS if x.number != s.number], 3)
            options = [s.name] + [x.name for x in pool]
            rng.shuffle(options)
            prompt = f"ما السورة التي ترتيبها {s.number} في المصحف؟"
            answer = options.index(s.name)
        elif kind == 2:
            pool = rng.sample([x for x in SURAHS if x.number != s.number], 3)
            options = [str(s.number)] + [str(x.number) for x in pool]
            rng.shuffle(options)
            prompt = f"ما رقم سورة {s.name} في المصحف؟"
            answer = options.index(str(s.number))
        else:
            options = ["مكية", "مدنية"]
            prompt = f"سورة {s.name} مكية أم مدنية؟"
            answer = options.index(s.revelation if s.revelation in options else "مكية")
        questions.append({"prompt": prompt, "options": options, "answer": answer})
    return questions


def question_for(day: date) -> dict:
    return build_questions(1, seed=day.toordinal())[0]


async def settings(session: AsyncSession) -> dict:
    row = await session.get(AppSetting, SETTING_KEY)
    points = DEFAULT_POINTS
    if row and isinstance(row.value, dict):
        value = row.value.get("points")
        if isinstance(value, int) and value >= 0:
            points = value
    return {"points": points}


async def answer_for(session: AsyncSession, user_id: int, day: date) -> DailyQuizAnswer | None:
    return (
        await session.execute(
            select(DailyQuizAnswer).where(
                DailyQuizAnswer.user_id == user_id, DailyQuizAnswer.day == day
            )
        )
    ).scalar_one_or_none()


async def record_answer(
    session: AsyncSession, user: User, day: date, option: int
) -> tuple[DailyQuizAnswer | None, int]:
    """يسجل الإجابة مرة واحدة في اليوم، ويمنح النقاط إن كانت صحيحة."""
    if await answer_for(session, user.id, day) is not None:
        return None, 0
    question = question_for(day)
    correct = option == question["answer"]
    row = DailyQuizAnswer(user_id=user.id, day=day, option=int(option), correct=correct)
    session.add(row)
    await session.flush()
    awarded = 0
    if correct:
        cfg = await settings(session)
        if cfg["points"] > 0:
            await points_service.add(
                session, user.id, cfg["points"], "daily_question", note=day.isoformat()
            )
            awarded = cfg["points"]
    return row, awarded


async def _correct_days(session: AsyncSession, user_id: int, today: date) -> set[date]:
    rows = (
        await session.execute(
            select(DailyQuizAnswer.day).where(
                DailyQuizAnswer.user_id == user_id,
                DailyQuizAnswer.correct.is_(True),
                DailyQuizAnswer.day >= today - timedelta(days=LOOKBACK_DAYS),
                DailyQuizAnswer.day <= today,
            )
        )
    ).scalars().all()
    return set(rows)


def _run_ending_at(days: set[date], end: date) -> int:
    count = 0
    cursor = end
    while cursor in days:
        count += 1
        cursor -= timedelta(days=1)
    return count


async def correct_streak(session: AsyncSession, user_id: int, today: date) -> int:
    """أيام الإجابات الصحيحة المتصلة، ولا ينكسر اليوم قبل انقضائه."""
    days = await _correct_days(session, user_id, today)
    if today in days:
        return _run_ending_at(days, today)
    return _run_ending_at(days, today - timedelta(days=1))


async def totals(session: AsyncSession, user_id: int) -> tuple[int, int]:
    total = (
        await session.execute(
            select(func.count(DailyQuizAnswer.id)).where(DailyQuizAnswer.user_id == user_id)
        )
    ).scalar_one()
    correct = (
        await session.execute(
            select(func.count(DailyQuizAnswer.id)).where(
                DailyQuizAnswer.user_id == user_id, DailyQuizAnswer.correct.is_(True)
            )
        )
    ).scalar_one()
    return int(total), int(correct)
