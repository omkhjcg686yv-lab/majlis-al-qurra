"""نقاط وملفات بحث: دفتر الحركات، الدعوات، أول ملف مجاني، الاسترجاع، والحد اليومي."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from docx import Document

from bot.database.models import PointsEntry, ResearchDoc, User
from bot.services import points_service, research_service


async def _user(session, uid=6001, name="طالب"):
    user = User(id=uid, first_name=name, username=f"u{uid}")
    session.add(user)
    await session.commit()
    return user


async def test_ledger_arithmetic(session):
    user = await _user(session)
    await points_service.add(session, user.id, 10, "referral", ref_id=7001)
    await points_service.add(session, user.id, 20, "adjust")
    assert await points_service.balance(session, user.id) == 30
    assert await points_service.spend(session, user.id, 20, "file") is True
    assert await points_service.balance(session, user.id) == 10
    # لا خصم بما لا يكفي
    assert await points_service.spend(session, user.id, 50, "file") is False
    assert await points_service.balance(session, user.id) == 10
    # استرجاع
    await points_service.add(session, user.id, 20, "refund")
    assert await points_service.balance(session, user.id) == 30
    reasons = (
        await session.execute(
            PointsEntry.__table__.select().with_only_columns(PointsEntry.reason)
        )
    ).scalars().all()
    assert reasons == ["referral", "adjust", "file", "refund"]


async def test_referral_credited_once_for_a_new_user_only(session):
    inviter = await _user(session, 6002, "الداعي")
    newbie = await _user(session, 6003, "صديق")
    assert await points_service.credit_referral(session, inviter.id, newbie) is True
    assert await points_service.balance(session, inviter.id) == 10
    # مرة ثانية لنفس الصديق: لا نقاط
    assert await points_service.credit_referral(session, inviter.id, newbie) is False
    assert await points_service.balance(session, inviter.id) == 10
    # دعوة النفس
    assert await points_service.credit_referral(session, inviter.id, inviter) is False
    # مستخدم قديم ضغط رابط دعوة: لا نقاط
    old = await _user(session, 6004, "قديم")
    old.joined_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    await session.commit()
    assert await points_service.credit_referral(session, inviter.id, old) is False
    assert await points_service.referral_count(session, inviter.id) == 1


async def test_first_file_is_free_then_paid(session):
    user = await _user(session, 6005)
    assert await points_service.is_first_file(session, user.id) is True
    session.add(ResearchDoc(user_id=user.id, topic="موضوع", pages=5, cost=0, status="ok"))
    await session.commit()
    assert await points_service.is_first_file(session, user.id) is False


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


async def test_refund_when_generation_fails(session, monkeypatch):
    from bot.handlers import research as handler

    user = await _user(session, 6006)
    await points_service.add(session, user.id, 30, "adjust")
    session.add(ResearchDoc(user_id=user.id, topic="سابق", pages=5, cost=20, status="ok"))
    await session.commit()
    assert await points_service.balance(session, user.id) == 30

    async def boom(topic, subject, pages):
        raise research_service.ResearchError("المساعد غير متاح الآن.")

    monkeypatch.setattr(research_service, "generate_content", boom)
    msg = FakeMessage()
    cfg = await points_service.settings(session)
    await handler._generate(msg, session, user, "أثر الطاقة المتجددة", None, 5, cfg)
    await session.commit()
    assert await points_service.balance(session, user.id) == 30  # استُرجعت النقاط
    assert msg.documents == []
    assert any("أُعيدت" in t for t in msg.texts)
    failed = (
        await session.execute(
            ResearchDoc.__table__.select().where(ResearchDoc.status == "failed")
        )
    ).first()
    assert failed is not None


async def test_daily_cap_blocks_a_fourth_file(session, monkeypatch):
    from bot.handlers import research as handler

    user = await _user(session, 6007)
    await points_service.add(session, user.id, 100, "adjust")
    for i in range(3):
        session.add(
            ResearchDoc(user_id=user.id, topic=f"موضوع {i}", pages=5, cost=20, status="ok")
        )
    await session.commit()
    cfg = await points_service.settings(session)
    assert cfg["daily_limit"] == 3
    msg = FakeMessage()
    await handler._generate(msg, session, user, "موضوع رابع", None, 5, cfg)
    assert any("الحد اليومي" in t for t in msg.texts)
    assert await points_service.balance(session, user.id) == 100  # لم يُخصم شيء


def test_docx_has_all_sections_and_the_honesty_line():
    data = research_service.normalize(
        {
            "title": "الطاقة المتجددة في مصر",
            "intro": "مقدمة عن الموضوع.",
            "sections": [{"heading": "المصادر الشمسية", "body": "نص القسم."}],
            "conclusion": "خاتمة البحث.",
            "sources": [{"title": "كتاب العلوم", "publisher": "وزارة التربية", "url": ""}],
        },
        "الطاقة المتجددة",
    )
    path = research_service.build_docx(data, "عمر", "العلوم", 5)
    try:
        doc = Document(str(path))
        text = "\n".join(p.text for p in doc.paragraphs)
        for expected in ["الطاقة المتجددة في مصر", "مقدمة", "المصادر الشمسية",
                         "خاتمة", "قائمة المصادر", "كتاب العلوم",
                         research_service.DISCLAIMER]:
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
