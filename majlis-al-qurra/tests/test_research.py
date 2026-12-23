"""نقاط وملفات بحث: الدفتر، الدعوات، منح المالك، الحدود، والتوليد على مراحل."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from docx import Document

from bot.database.models import PointsEntry, ResearchDoc, User
from bot.services import points_service, research_service


async def _user(session, uid=6001, name="طالب", username=None):
    user = User(id=uid, first_name=name, username=username or f"u{uid}")
    session.add(user)
    await session.commit()
    return user


def _outline(sections=4):
    return json.dumps(
        {
            "title": "الطاقة المتجددة في مصر",
            "sections": [
                {"heading": f"القسم {i}", "points": ["تعريف", "أمثلة"]}
                for i in range(1, sections + 1)
            ],
            "sources": [{"title": "كتاب العلوم", "publisher": "الوزارة", "url": ""}],
        },
        ensure_ascii=False,
    )


def _words(n):
    return " ".join(["كلمة"] * n)


async def test_default_numbers():
    cfg = dict(points_service.DEFAULTS)
    assert cfg["file_cost"] == 60
    assert cfg["referral_reward"] == 30
    assert cfg["default_pages"] == 5


async def test_ledger_arithmetic_and_refund(session):
    user = await _user(session)
    await points_service.add(session, user.id, 30, "referral", ref_id=7001)
    await points_service.add(session, user.id, 90, "grant", note="مكافأة")
    assert await points_service.balance(session, user.id) == 120
    assert await points_service.spend(session, user.id, 60, "file") is True
    assert await points_service.balance(session, user.id) == 60
    assert await points_service.spend(session, user.id, 90, "file") is False
    await points_service.add(session, user.id, 60, "refund")
    assert await points_service.balance(session, user.id) == 120
    reasons = (
        await session.execute(
            PointsEntry.__table__.select().with_only_columns(PointsEntry.reason)
        )
    ).scalars().all()
    assert list(reasons) == ["referral", "grant", "file", "refund"]


async def test_no_free_first_file(session):
    from bot.handlers import research as handler

    user = await _user(session, 6002)
    cfg = await points_service.settings(session)
    msg = FakeMessage()
    await handler._generate(msg, session, user, "أثر الطاقة المتجددة", None, 5, cfg)
    assert await points_service.balance(session, user.id) == 0
    assert any("60" in t for t in msg.texts)
    assert msg.documents == []


async def test_referral_credited_once_for_a_new_user_only(session):
    inviter = await _user(session, 6003, "الداعي")
    newbie = await _user(session, 6004, "صديق")
    assert await points_service.credit_referral(session, inviter.id, newbie) is True
    assert await points_service.balance(session, inviter.id) == 30
    assert await points_service.credit_referral(session, inviter.id, newbie) is False
    assert await points_service.balance(session, inviter.id) == 30
    assert await points_service.credit_referral(session, inviter.id, inviter) is False
    old = await _user(session, 6005, "قديم")
    old.joined_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    await session.commit()
    assert await points_service.credit_referral(session, inviter.id, old) is False


def test_page_bounds_and_outline_scaling():
    assert research_service.clamp_pages(0) == 1
    assert research_service.clamp_pages(1) == 1
    assert research_service.clamp_pages(25) == 25
    assert research_service.clamp_pages(99) == 25
    small = research_service.plan(1)
    big = research_service.plan(25)
    assert small["sections"] >= 2
    assert big["sections"] > small["sections"]
    assert big["sections"] <= 12
    assert big["per_section"] > small["per_section"]
    assert abs(big["total_words"] - 25 * research_service.WORDS_PER_PAGE) < 1
    planned = (
        big["intro_words"] + big["conclusion_words"] + big["sections"] * big["per_section"]
    )
    assert planned <= big["total_words"] + 50


async def test_thin_section_is_retried_once(monkeypatch):
    calls = {"sections": 0, "retries": 0}

    async def fake_chat(system, user, *, max_tokens, temperature=0.5):
        if "JSON" in user:
            return _outline(2)
        if "أعد كتابة القسم" in user:
            calls["retries"] += 1
            return _words(300)
        if "مقدمة بحث" in user:
            return _words(160)
        if "خاتمة بحث" in user:
            return _words(160)
        calls["sections"] += 1
        return _words(30)

    monkeypatch.setattr(research_service, "_chat", fake_chat)
    data = await research_service.generate("الطاقة المتجددة", "العلوم", 3)
    assert calls["sections"] == 2
    assert calls["retries"] == 2
    assert all(len(item["body"].split()) > 100 for item in data["sections"])


async def test_partial_failure_raises_and_refunds(session, monkeypatch):
    from bot.handlers import research as handler

    user = await _user(session, 6006)
    await points_service.add(session, user.id, 60, "grant", note="رصيد اختبار")
    session.add(ResearchDoc(user_id=user.id, topic="سابق", pages=5, cost=60, status="ok"))
    await session.commit()

    state = {"n": 0}

    async def failing_chat(system, user_prompt, *, max_tokens, temperature=0.5):
        state["n"] += 1
        if "JSON" in user_prompt:
            return _outline(4)
        if "مقدمة بحث" in user_prompt:
            return _words(160)
        if state["n"] == 3:
            raise research_service.ResearchError("انقطع الاتصال بالمساعد.")
        return _words(200)

    monkeypatch.setattr(research_service, "_chat", failing_chat)
    msg = FakeMessage()
    cfg = await points_service.settings(session)
    await handler._generate(msg, session, user, "أثر الطاقة المتجددة", None, 5, cfg)
    await session.commit()
    assert await points_service.balance(session, user.id) == 60
    assert msg.documents == []
    assert any("أُعيدت" in t for t in msg.texts)
    failed = (
        await session.execute(
            ResearchDoc.__table__.select().where(ResearchDoc.status == "failed")
        )
    ).first()
    assert failed is not None


async def test_daily_cap_blocks_a_fourth_file(session):
    from bot.handlers import research as handler

    user = await _user(session, 6007)
    await points_service.add(session, user.id, 400, "grant", note="رصيد")
    for i in range(3):
        session.add(
            ResearchDoc(user_id=user.id, topic=f"موضوع {i}", pages=5, cost=60, status="ok")
        )
    await session.commit()
    cfg = await points_service.settings(session)
    msg = FakeMessage()
    await handler._generate(msg, session, user, "موضوع رابع", None, 5, cfg)
    assert any("الحد اليومي" in t for t in msg.texts)
    assert await points_service.balance(session, user.id) == 400


def test_docx_has_all_sections_and_the_honesty_line():
    data = {
        "title": "الطاقة المتجددة في مصر",
        "intro": "مقدمة عن الموضوع.",
        "sections": [{"heading": "المصادر الشمسية", "body": "نص القسم. تفصيل آخر."}],
        "conclusion": "خاتمة البحث.",
        "sources": [{"title": "كتاب العلوم", "publisher": "وزارة التربية", "url": ""}],
    }
    path = research_service.build_docx(data, "عمر", "العلوم", 5)
    try:
        doc = Document(str(path))
        text = "\n".join(p.text for p in doc.paragraphs)
        for expected in [
            "الطاقة المتجددة في مصر",
            "مقدمة",
            "المصادر الشمسية",
            "خاتمة",
            "قائمة المصادر",
            "كتاب العلوم",
            research_service.DISCLAIMER,
        ]:
            assert expected in text, expected
        assert path.stat().st_size > 5000
    finally:
        path.unlink()


def test_topic_validation_rejects_nonsense():
    from bot.handlers.research import _valid_topic

    assert _valid_topic("أثر الطاقة المتجددة في مصر")[0] is True
    assert _valid_topic("ا")[0] is False
    assert _valid_topic("1234")[0] is False
    assert _valid_topic("اااااااااا")[0] is False


class FakeMessage:
    def __init__(self):
        self.texts: list[str] = []
        self.documents: list[dict] = []

    async def answer(self, text, **kwargs):
        self.texts.append(text)
        return FakeStatus()

    async def answer_document(self, document, caption=None, **kwargs):
        self.documents.append({"document": document, "caption": caption})
        return FakeStatus()


class FakeStatus:
    async def delete(self):
        return True

    async def edit_text(self, text, **kwargs):
        return True
