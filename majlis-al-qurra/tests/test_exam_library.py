from __future__ import annotations

import pytest
from sqlalchemy import func, select

from bot.database.models import Exam, ExamClaim, ExamRequest
from bot.services import exam_library
from bot.services.exam_library import ExamIntent, parse_exam_request


@pytest.mark.parametrize(
    "text, subject, scope, ordinal, difficulty",
    [
        ("عايز امتحان عربي", "arabic", None, None, None),
        ("عاوز امتحان على الفصل الأول في التاريخ", "history", "chapter", 1, None),
        ("عاوز امتحان على الترم الأول كامل", None, "term", 1, None),
        ("عاوز امتحان رياضيات على المنهج كله", "math", "full", None, None),
        ("عاوز امتحان صعب جدًا في الإنجليزي", "english", None, None, "hard"),
        ("عاوز امتحان على الدرس الثالث", None, "lesson", 3, None),
        ("امتحان فيزياء على الفصل الأول", "physics", "chapter", 1, None),
        ("محتاج امتحان كيمياء سهل", "chemistry", None, None, "easy"),
        ("ممكن امتحان في الوحدة الأولى تاريخ", "history", "unit", 1, None),
        ("حد عنده امتحان رياضيات؟", "math", None, None, None),
        ("امتحان الفيزياء على الفصل الأول", "physics", "chapter", 1, None),
    ],
)
def test_parse_exam_request(text, subject, scope, ordinal, difficulty):
    intent = parse_exam_request(text)
    assert intent is not None
    assert intent.subject == subject
    assert intent.scope == scope
    assert intent.ordinal == ordinal
    assert intent.difficulty == difficulty


@pytest.mark.parametrize(
    "text",
    [
        "الامتحان كان صعب النهاردة",
        "امتحانات بكرة الصبح إن شاء الله",
        "ربنا يوفقنا في الامتحان",
        "هات سورة النساء بصوت الحصري",
        "عايز تفسير آية الكرسي",
        "الامتحان العربي كان سهل",
        "الامتحان ده صعب",
        "امتحان العربي النهاردة كان سهل",
        "امتحان بكرة الصبح إن شاء الله",
    ],
)
def test_not_an_exam_request(text):
    assert parse_exam_request(text) is None


async def test_seed_is_idempotent(session):
    first = await exam_library.seed_exams(session)
    second = await exam_library.seed_exams(session)
    assert first == len(exam_library.SEED_EXAMS)
    assert second == 0
    total = (await session.execute(select(func.count(Exam.id)))).scalar_one()
    assert total == len(exam_library.SEED_EXAMS)


async def test_send_once_per_subject(session):
    await exam_library.seed_exams(session)
    user_id = 555

    first = await exam_library.handle_request(session, user_id, "عايز امتحان عربي")
    assert first["action"] == "sent"
    assert first["exam"].subject == "arabic"

    again = await exam_library.handle_request(session, user_id, "عاوز امتحان عربي تاني")
    assert again["action"] == "already"

    other = await exam_library.handle_request(session, user_id, "عايز امتحان فيزياء")
    assert other["action"] == "sent"
    assert other["exam"].subject == "physics"

    claims = (
        await session.execute(select(ExamClaim).where(ExamClaim.user_id == user_id))
    ).scalars().all()
    assert {c.subject for c in claims} == {"arabic", "physics"}


async def test_claim_is_per_user_id(session):
    await exam_library.seed_exams(session)
    a = await exam_library.handle_request(session, 1001, "عايز امتحان عربي")
    b = await exam_library.handle_request(session, 1002, "عايز امتحان عربي")
    assert a["action"] == "sent"
    assert b["action"] == "sent"


async def test_scope_is_strict_and_request_logged(session):
    await exam_library.seed_exams(session)
    result = await exam_library.handle_request(
        session, 777, "عاوز امتحان فيزياء على الفصل الثالث"
    )
    assert result["action"] == "unavailable"
    logged = (await session.execute(select(ExamRequest))).scalars().all()
    assert len(logged) == 1
    assert logged[0].subject == "physics"
    assert logged[0].scope == "chapter"


async def test_chapter_one_prefers_single_chapter_exam(session):
    await exam_library.seed_exams(session)
    result = await exam_library.handle_request(session, 888, "عايز امتحان فيزياء على الفصل الأول")
    assert result["action"] == "sent"
    assert result["exam"].slug == "physics-ch1-hard"


async def test_missing_subject_is_logged_not_sent(session):
    await exam_library.seed_exams(session)
    result = await exam_library.handle_request(session, 999, "عايز امتحان كيمياء")
    assert result["action"] == "unavailable"
    assert result["reason"] == "no_subject"


async def test_ask_subject_when_unknown(session):
    await exam_library.seed_exams(session)
    result = await exam_library.handle_request(session, 1234, "عاوز امتحان صعب")
    assert result["action"] == "ask_subject"


async def test_choice_after_ask_subject(session):
    await exam_library.seed_exams(session)
    result = await exam_library.handle_request(
        session, 4321, "امتحان انجليزي", subject="english", difficulty="hard"
    )
    assert result["action"] == "sent"
    assert result["exam"].subject == "english"


async def test_format_contains_link_and_facts(session):
    await exam_library.seed_exams(session)
    exam = (
        await session.execute(select(Exam).where(Exam.slug == "physics-ch1-hard"))
    ).scalar_one()
    text = exam_library.format_exam(exam)
    assert exam.url in text
    assert "30 سؤال" in text
    assert "90 دقيقة" in text


async def test_deleted_exam_is_not_sent(session):
    await exam_library.seed_exams(session)
    exam = (
        await session.execute(select(Exam).where(Exam.slug == "history-t2-units1-2"))
    ).scalar_one()
    exam.is_active = False
    await session.flush()
    result = await exam_library.handle_request(session, 2468, "عايز امتحان تاريخ")
    assert result["action"] == "unavailable"


def test_intent_dataclass_defaults():
    intent = ExamIntent(raw="test")
    assert intent.subject is None and intent.scope is None
