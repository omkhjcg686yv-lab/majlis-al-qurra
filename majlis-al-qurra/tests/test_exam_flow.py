"""تدفق الامتحانات في الجروب: رد مرتبط برسالة الطالب، ومنع التكرار لكل User ID."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User as TgUser

from bot.config.settings import get_settings
from bot.security.rate_limit import limiter
from bot.services import exam_library
from tests.test_flows import FakeSession, shared_dp  # noqa: F401 - نفس الـ Dispatcher الوحيد في العملية

GROUP_ID = -1001234567890


def _group_update(user_id: int, text: str, update_id: int = 1, *, is_bot: bool = False) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=10,
            date=datetime.now(timezone.utc),
            chat=Chat(id=GROUP_ID, type="supergroup", title="المتميزون"),
            from_user=TgUser(id=user_id, is_bot=is_bot, first_name="طالب", username=f"u{user_id}"),
            text=text,
        ),
    )


def _private_update(user_id: int, text: str, update_id: int = 1) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=20,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=TgUser(id=user_id, is_bot=False, first_name="طالب"),
            text=text,
        ),
    )


@pytest.fixture
def bot():
    return Bot(
        token="123456:TESTTOKEN",
        session=FakeSession(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


@pytest.fixture
def dp(monkeypatch, session_factory, bot, shared_dp):
    monkeypatch.setenv("OWNER_ID", "7001")
    monkeypatch.setenv("BOT_TOKEN", "123456:TESTTOKEN")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    get_settings.cache_clear()
    import bot.middleware.app as app_mw

    monkeypatch.setattr(app_mw, "get_session_factory", lambda: session_factory)
    for uid in (8001, 8002, 8003, 7001):
        limiter.reset(uid)
    return shared_dp


async def _seed(session_factory):
    async with session_factory() as s:
        await exam_library.seed_exams(s)
        await s.commit()


def _sends(bot):
    return [c for c in bot.session.calls if isinstance(c, SendMessage)]


async def test_group_request_gets_reply_with_exam(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _group_update(8001, "عايز امتحان عربي"))
    sends = _sends(bot)
    assert sends, "البوت لازم يرد في الجروب"
    last = sends[-1]
    assert last.chat_id == GROUP_ID
    assert last.reply_parameters and last.reply_parameters.message_id == 10
    assert "arabic-exam-t2.html" in last.text
    assert "طالب" not in last.text  # لا بيانات عن غيره


async def test_second_request_same_subject_is_refused(dp, bot, session_factory):
    await _seed(session_factory)
    await dp.feed_update(bot, _group_update(8002, "عايز امتحان فيزياء", update_id=11))
    bot.session.calls.clear()
    await dp.feed_update(bot, _group_update(8002, "عاوز امتحان فيزياء تاني", update_id=12))
    sends = _sends(bot)
    assert sends
    assert "حصلت بالفعل" in sends[-1].text
    assert "http" not in sends[-1].text


async def test_other_subject_allowed_and_other_student_independent(dp, bot, session_factory):
    await _seed(session_factory)
    await dp.feed_update(bot, _group_update(8001, "عايز امتحان عربي", update_id=21))
    bot.session.calls.clear()
    await dp.feed_update(bot, _group_update(8001, "عايز امتحان انجليزي", update_id=22))
    sends = _sends(bot)
    assert sends and "ultimate-english-exam.html" in sends[-1].text
    bot.session.calls.clear()
    await dp.feed_update(bot, _group_update(8003, "عايز امتحان عربي", update_id=23))
    sends = _sends(bot)
    assert sends and "arabic-exam-t2.html" in sends[-1].text


async def test_silent_for_ordinary_group_chat(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _group_update(8001, "الامتحان كان صعب النهاردة"))
    assert _sends(bot) == []


async def test_ignores_bot_senders(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _group_update(9001, "عايز امتحان عربي", is_bot=True))
    assert _sends(bot) == []


async def test_unavailable_is_reported_and_logged(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _group_update(8001, "عايز امتحان كيمياء"))
    sends = _sends(bot)
    assert sends and "مش متوفر" in sends[-1].text
    from sqlalchemy import select

    from bot.database.models import ExamRequest

    async with session_factory() as s:
        rows = (await s.execute(select(ExamRequest))).scalars().all()
    assert rows and rows[0].subject == "chemistry"


async def test_private_chat_still_works(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _private_update(8001, "عايز امتحان تاريخ"))
    sends = _sends(bot)
    assert sends and "history-exam-t2.html" in sends[-1].text


async def test_owner_panel_exams_is_owner_only(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    update = Update(
        update_id=31,
        callback_query=CallbackQuery(
            id="cb-ex",
            from_user=TgUser(id=8001, is_bot=False, first_name="طالب"),
            chat_instance="ci",
            data="adm:exams",
            message=Message(
                message_id=40,
                date=datetime.now(timezone.utc),
                chat=Chat(id=8001, type="private"),
                text="old",
            ),
        ),
    )
    await dp.feed_update(bot, update)
    alerts = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert alerts and alerts[-1].show_alert
    assert not [c for c in bot.session.calls if isinstance(c, EditMessageText)]


async def test_owner_sees_exams_panel(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    update = Update(
        update_id=32,
        callback_query=CallbackQuery(
            id="cb-ex2",
            from_user=TgUser(id=7001, is_bot=False, first_name="المالك"),
            chat_instance="ci",
            data="adm:exams",
            message=Message(
                message_id=41,
                date=datetime.now(timezone.utc),
                chat=Chat(id=7001, type="private"),
                text="old",
            ),
        ),
    )
    await dp.feed_update(bot, update)
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "مكتبة الامتحانات" in edits[-1].text
    labels = [b.text for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert any("إضافة امتحان" in x for x in labels)
    assert any("مين استلم" in x for x in labels)
    assert any("إعادة ضبط" in x for x in labels)


def _cb(update_id: int, data: str, user_id: int = 7001) -> Update:
    return Update(
        update_id=update_id,
        callback_query=CallbackQuery(
            id=f"cb-{update_id}",
            from_user=TgUser(id=user_id, is_bot=False, first_name="المالك"),
            chat_instance="ci",
            data=data,
            message=Message(
                message_id=50,
                date=datetime.now(timezone.utc),
                chat=Chat(id=user_id, type="private"),
                text="old",
            ),
        ),
    )


async def test_owner_add_exam_flow_saves_to_library(dp, bot, session_factory, monkeypatch):
    await _seed(session_factory)
    import bot.handlers.admin.exams as admin_exams

    async def _ok(url: str) -> bool:
        return True

    monkeypatch.setattr(admin_exams, "_url_ok", _ok)
    for uid in (1, 2, 3, 4):
        await dp.feed_update(bot, _cb(60 + uid, ["adm:exa:add", "adm:exa:sub:chemistry",
                                                 "adm:exa:sc:chapter", "adm:exa:df:easy"][uid - 1]))
    bot.session.calls.clear()
    await dp.feed_update(
        bot,
        Update(
            update_id=70,
            message=Message(
                message_id=55,
                date=datetime.now(timezone.utc),
                chat=Chat(id=7001, type="private"),
                from_user=TgUser(id=7001, is_bot=False, first_name="المالك"),
                text="امتحان الكيمياء — الفصل الأول | https://example.com/chem1.html | الفصل الأول | 25 | 25 | 60",
            ),
        ),
    )
    from sqlalchemy import select

    from bot.database.models import Exam

    async with session_factory() as s:
        row = (
            await s.execute(select(Exam).where(Exam.subject == "chemistry"))
        ).scalar_one()
    assert row.questions == 25 and row.marks == 25 and row.minutes == 60
    assert row.scope_label == "الفصل الأول"
    assert row.scope == "chapter" and row.difficulty == "easy"
    sends = _sends(bot)
    assert sends and "اتضاف" in sends[-1].text


async def test_owner_reset_entitlement(dp, bot, session_factory):
    await _seed(session_factory)
    await dp.feed_update(bot, _group_update(8001, "عايز امتحان عربي", update_id=81))
    await dp.feed_update(bot, _cb(82, "adm:exa:reset"))
    bot.session.calls.clear()
    await dp.feed_update(
        bot,
        Update(
            update_id=83,
            message=Message(
                message_id=56,
                date=datetime.now(timezone.utc),
                chat=Chat(id=7001, type="private"),
                from_user=TgUser(id=7001, is_bot=False, first_name="المالك"),
                text="8001",
            ),
        ),
    )
    sends = _sends(bot)
    assert sends and "8001" in sends[-1].text
    await dp.feed_update(bot, _cb(84, "adm:exar:8001:all"))
    from sqlalchemy import select

    from bot.database.models import ExamClaim

    async with session_factory() as s:
        left = (await s.execute(select(ExamClaim).where(ExamClaim.user_id == 8001))).scalars().all()
    assert left == []
    bot.session.calls.clear()
    await dp.feed_update(bot, _group_update(8001, "عايز امتحان عربي", update_id=85))
    sends = _sends(bot)
    assert sends and "arabic-exam-t2.html" in sends[-1].text
