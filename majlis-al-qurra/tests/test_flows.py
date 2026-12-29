"""اختبارات تدفق حقيقية عبر Dispatcher مع جلسة Bot وهمية (بدون شبكة) وSQLite مؤقتة."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    SendAudio,
    SendMessage,
    SendPhoto,
)
from aiogram.types import CallbackQuery, Chat, Message, Update, User as TgUser

from bot.config.settings import get_settings
from bot.security.rate_limit import limiter


class FakeSession:
    def __init__(self):
        self.calls = []

    async def __call__(self, bot, method, timeout=None):
        return await self.make_request(bot, method, timeout=timeout)

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        name = type(method).__name__
        if name == "GetMe":
            return TgUser(id=999999, is_bot=True, first_name="MajlisBot", username="majlis_test_bot")
        if name in ("AnswerCallbackQuery", "SendChatAction", "SetMyCommands", "DeleteWebhook"):
            return True
        if name in ("SendMessage", "EditMessageText", "SendPhoto"):
            chat_id = method.chat_id
            # الرسائل الحقيقية مرتبطة بالبوت، ومنها يأتي حذف رسالة الحالة
            return Message(
                message_id=100 + len(self.calls),
                date=datetime.now(timezone.utc),
                chat=Chat(id=int(chat_id), type="private"),
                text=getattr(method, "text", None) or getattr(method, "caption", None),
            ).as_(bot)
        return True

    async def close(self):
        return None


def _message_update(user_id: int, text: str, update_id: int = 1) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=10,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=TgUser(id=user_id, is_bot=False, first_name="أحمد", username="ahmed"),
            text=text,
        ),
    )


def _callback_update(user_id: int, data: str, update_id: int = 2) -> Update:
    return Update(
        update_id=update_id,
        callback_query=CallbackQuery(
            id="cb-1",
            from_user=TgUser(id=user_id, is_bot=False, first_name="أحمد", username="ahmed"),
            chat_instance="ci",
            data=data,
            message=Message(
                message_id=11,
                date=datetime.now(timezone.utc),
                chat=Chat(id=user_id, type="private"),
                text="old",
            ),
        ),
    )


@pytest.fixture
def bot():
    return Bot(
        token="123456:TESTTOKEN",
        session=FakeSession(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


_SHARED_DP = None


@pytest.fixture(scope="module")
def shared_dp():
    global _SHARED_DP
    if _SHARED_DP is None:
        from bot.main import create_dispatcher
        _SHARED_DP = create_dispatcher()
    return _SHARED_DP


@pytest.fixture
def dp(monkeypatch, session_factory, bot, shared_dp):
    monkeypatch.setenv("OWNER_ID", "7001")
    monkeypatch.setenv("BOT_TOKEN", "123456:TESTTOKEN")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    get_settings.cache_clear()
    import bot.middleware.app as app_mw
    monkeypatch.setattr(app_mw, "get_session_factory", lambda: session_factory)
    limiter.reset(7001)
    limiter.reset(8001)
    return shared_dp


async def _seed(session_factory):
    from bot.services.seed_service import seed_all
    async with session_factory() as s:
        await seed_all(s)


async def test_start_creates_user_and_shows_menu(dp, bot, session_factory):
    await dp.feed_update(bot, _message_update(8001, "/start"))
    from sqlalchemy import select
    from bot.database.models import User
    async with session_factory() as s:
        u = (await s.execute(select(User).where(User.id == 8001))).scalar_one()
        assert u.first_name == "أحمد"
    sends = [c for c in bot.session.calls if isinstance(c, (SendMessage, SendPhoto))]
    assert sends
    markup = sends[-1].reply_markup
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert any("القرآن والتلاوات" in x for x in labels)
    assert any("محافل القراء" in x for x in labels)
    assert any("حسابي وإعداداتي" in x for x in labels)
    # non-owner doesn't see owner panel
    assert not any("لوحة المالك" in x for x in labels)


async def test_owner_sees_owner_panel_button(dp, bot):
    await dp.feed_update(bot, _message_update(7001, "/start"))
    sends = [c for c in bot.session.calls if isinstance(c, (SendMessage, SendPhoto))]
    labels = [b.text for row in sends[-1].reply_markup.inline_keyboard for b in row]
    assert any("لوحة المالك" in x for x in labels)


async def test_sections_open_without_errors(dp, bot, session_factory):
    await _seed(session_factory)
    for cb in ["m:quran", "m:mushaf", "m:radio", "m:adhkar", "m:hadith", "m:haram",
               "m:tasbih", "m:library", "m:community", "m:favorites", "m:account"]:
        bot.session.calls.clear()
        await dp.feed_update(bot, _callback_update(8001, cb))
        edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
        assert edits, f"no edit_text produced for {cb}"
        assert edits[-1].text and len(edits[-1].text) > 10


async def test_quran_reciters_list_and_search_prompt(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:reciters:0"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "القراء" in edits[-1].text
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:search_reciter"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "اكتب" in edits[-1].text
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(8001, "العفاسي", update_id=3))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "العفاسي" in sends[-1].text


async def test_quran_minshawi_hub_lists_four_versions(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:minshawi"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "المنشاوي" in edits[-1].text
    cbs = [
        b.callback_data
        for row in edits[-1].reply_markup.inline_keyboard
        for b in row
        if b.callback_data and b.callback_data.startswith("q:reciter:")
    ]
    assert len(set(cbs)) == 4


async def _add_husary(session_factory, count: int = 2) -> None:
    from bot.services import mahafil_service

    async with session_factory() as s:
        for index in range(count):
            await mahafil_service.import_recording(
                s,
                file_id=f"HU{index}",
                file_unique_id=f"HU-{index}",
                title=f"سورة البقرة — الحصري {index}",
                media_kind="audio",
                reciter="husary",
                section="murattal",
                surah_number=2,
            )
        # الفهرس يُبنى عند التشغيل؛ الاختبار يبنيه ليختبر البحث نفسه
        await mahafil_service.reindex_surahs(s)
        await s.commit()


def _keyboard_calls(calls):
    edits = [c for c in calls if isinstance(c, EditMessageText)]
    assert edits, "لا شاشة"
    rows = edits[-1].reply_markup.inline_keyboard
    return (
        edits[-1].text,
        [b.callback_data for row in rows for b in row],
        [b.text for row in rows for b in row],
    )


async def _walk_to_first_audio(dp, bot, reciter: str, section: str) -> str:
    """يمشي: قارئ ← قسم ← سورة ← أول عنصر، ويعيد file_id الذي أُرسل."""
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"q:mahafil:{reciter}:0", update_id=80))
    _, cbs, _ = _keyboard_calls(bot.session.calls)
    sections = [c for c in cbs if (c or "").startswith("q:mahfil:sec:")]
    assert sections, cbs
    assert all(c.split(":")[3] == reciter for c in sections), sections
    target = next(c for c in sections if f":{section}:" in c)

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, target, update_id=81))
    text, cbs, _ = _keyboard_calls(bot.session.calls)
    surahs = [c for c in cbs if (c or "").startswith("q:mahfil:surah:")]
    assert surahs, cbs
    assert all(c.split(":")[3] == reciter for c in surahs), surahs

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, surahs[0], update_id=82))
    _, cbs, _ = _keyboard_calls(bot.session.calls)
    plays = [c for c in cbs if (c or "").startswith("q:mahfil:play:")]
    assert plays, cbs

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, plays[0], update_id=83))
    audios = [c for c in bot.session.calls if isinstance(c, SendAudio)]
    assert audios, "لم يُرسل صوت"
    return audios[-1].audio


async def test_husary_browse_serves_only_husary(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)
    await _add_husary(session_factory)
    served = await _walk_to_first_audio(dp, bot, "husary", "murattal")
    assert served.startswith("HU"), served


async def test_minshawi_browse_serves_only_minshawi(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)
    await _add_husary(session_factory)
    served = await _walk_to_first_audio(dp, bot, "minshawi", "hafalat")
    assert served.startswith("F-A"), served


async def test_old_section_callback_never_shows_the_wrong_reciter(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)
    await _add_husary(session_factory)
    bot.session.calls.clear()
    # بيانات قديمة بلا قارئ: يجب أن تعود إلى شاشة القراء لا إلى المنشاوي
    await dp.feed_update(bot, _callback_update(8001, "q:mahfil:sec:unsorted:0", update_id=90))
    text, cbs, labels = _keyboard_calls(bot.session.calls)
    assert "اختر القارئ" in text, text
    assert "q:mahafil:husary:0" in cbs and "q:mahafil:minshawi:0" in cbs
    assert not any("تسجيلًا في" in label for label in labels)


async def test_mahafil_reciters_screen_lists_both(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)
    await _add_husary(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:mahafil:0", update_id=60))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    labels = [b.text for row in edits[-1].reply_markup.inline_keyboard for b in row]
    callbacks = [b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert any("المنشاوي" in x for x in labels), labels
    assert any("الحصري" in x for x in labels), labels
    assert "q:mahafil:minshawi:0" in callbacks
    assert "q:mahafil:husary:0" in callbacks
    assert "q:mahfil:find:all" in callbacks


async def test_husary_section_never_shows_minshawi_items(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)   # عناصر المنشاوي في قسم hafalat
    await _add_husary(session_factory)    # عناصر الحصري في قسم murattal
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:mahafil:husary:0", update_id=61))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    labels = [b.text for row in edits[-1].reply_markup.inline_keyboard for b in row]
    # قسم hafalat يخص المنشاوي، فلا يظهر عند الحصري
    assert not any("حفلات" in x for x in labels), labels
    assert any("مرتل" in x for x in labels), labels


async def test_surah_search_scoped_per_reciter(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)
    await _add_husary(session_factory)
    # عند الحصري: البقرة نسختان فقط
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:find:husary", update_id=62))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "الحصري" in sends[-1].text
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(7001, "البقرة", update_id=63))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends
    assert "2 تسجيلًا" in sends[-1].text, sends[-1].text
    # في كل القراء: أكثر من ذلك
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:find:all", update_id=64))
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(7001, "البقرة", update_id=65))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends
    assert "في كل القراء" in sends[-1].text
    assert "4 تسجيلًا" in sends[-1].text, sends[-1].text


async def test_main_menu_is_a_grid_of_at_most_eight_entries(dp, bot):
    from bot.keyboards.common import MENU_GROUPS

    await dp.feed_update(bot, _message_update(8001, "/start", update_id=701))
    sends = [c for c in bot.session.calls if isinstance(c, (SendMessage, SendPhoto))]
    rows = sends[-1].reply_markup.inline_keyboard
    # تسعة مداخل: القسم التاسع «معاذ عليان» أضافه المالك كمدخل مستقل
    assert len(MENU_GROUPS) <= 9
    assert all(len(row) <= 2 for row in rows), [len(r) for r in rows]
    # خمسة صفوف: المدخل التاسع «معاذ عليان» أضافه المالك، فبقي كل مدخل ظاهرًا
    assert len(rows) <= 5, [len(r) for r in rows]
    labels = [b.text for row in rows for b in row]
    assert len(labels) == len(MENU_GROUPS)


async def test_owner_panel_is_last_and_alone(dp, bot):
    await dp.feed_update(bot, _message_update(7001, "/start", update_id=702))
    sends = [c for c in bot.session.calls if isinstance(c, (SendMessage, SendPhoto))]
    rows = sends[-1].reply_markup.inline_keyboard
    assert len(rows[-1]) == 1 and "لوحة المالك" in rows[-1][0].text


async def test_every_old_section_is_still_reachable_from_the_menu(dp, bot, session_factory):
    from bot.keyboards.common import MENU_GROUPS

    reachable = set()
    for group in MENU_GROUPS:
        if group.get("direct"):
            reachable.add(group["direct"])
        else:
            reachable |= {data for _, data in group["items"]}
    assert {
        "m:quran", "m:mushaf", "m:radio", "m:adhkar", "m:hadith", "m:haram",
        "m:assistant", "m:prayer", "m:tasbih", "m:library", "m:research",
        "m:community", "m:favorites", "m:more", "m:account",
    } <= reachable
    assert "q:mahafil:0" in reachable


async def test_group_screens_have_back_and_home_in_the_same_place(dp, bot):
    from bot.keyboards.common import MENU_GROUPS

    for group in MENU_GROUPS:
        if group.get("direct"):
            continue
        bot.session.calls.clear()
        await dp.feed_update(
            bot, _callback_update(8001, f"m:group:{group['key']}", update_id=703)
        )
        text, cbs, labels = _keyboard_calls(bot.session.calls)
        assert "›" in text, text
        assert cbs[-2:] == ["menu:main", "menu:main"], cbs
        assert labels[-2:] == ["🔙 رجوع", "🏠 الرئيسية"], labels


async def test_section_homes_always_offer_a_way_out(dp, bot, session_factory):
    await _seed(session_factory)
    for cb in [
        "m:quran", "m:mushaf", "m:radio", "m:adhkar", "m:hadith", "m:haram",
        "m:tasbih", "m:library", "m:research", "m:community", "m:favorites",
        "m:account", "m:more", "q:mahafil:0",
    ]:
        bot.session.calls.clear()
        await dp.feed_update(bot, _callback_update(8001, cb, update_id=704))
        edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
        sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
        shown = edits or sends
        assert shown, f"no screen for {cb}"
        markup = shown[-1].reply_markup
        assert markup is not None, cb
        datas = [b.callback_data for row in markup.inline_keyboard for b in row]
        assert "menu:main" in datas, f"{cb} بلا مخرج إلى الرئيسية: {datas}"


async def test_main_menu_has_a_mahafil_shortcut(dp, bot):
    await dp.feed_update(bot, _message_update(8001, "/start", update_id=31))
    sends = [c for c in bot.session.calls if isinstance(c, (SendMessage, SendPhoto))]
    pairs = [
        (b.text, b.callback_data)
        for row in sends[-1].reply_markup.inline_keyboard
        for b in row
    ]
    mahafil = [data for text, data in pairs if "محافل" in text]
    assert mahafil == ["q:mahafil:0"]
    # بقية المجموعات كما هي
    assert any("القرآن والتلاوات" in text for text, _ in pairs)


async def test_mahafil_shortcut_opens_the_section(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:mahafil:minshawi:0", update_id=32))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "محافل" in edits[-1].text


async def test_mahafil_text_opens_the_section_instead_of_the_assistant(
    dp, bot, session_factory, monkeypatch
):
    await _seed(session_factory)
    asked: list[str] = []

    async def fake_ask(session, user_id, prompt, **kwargs):
        asked.append(prompt)
        return "رد المساعد", None

    monkeypatch.setattr("bot.handlers.assistant.ask", fake_ask)
    for index, text in enumerate(["محافل", "محافل الشيخ", "اعرض محافل الشيخ"], start=40):
        bot.session.calls.clear()
        asked.clear()
        await dp.feed_update(bot, _message_update(8001, text, update_id=index))
        sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
        assert sends, text
        assert "محافل" in sends[-1].text
        assert not asked, f"الرسالة «{text}» ذهبت إلى المساعد"


async def test_mahafil_question_still_goes_to_the_assistant(dp, bot, monkeypatch):
    asked: list[str] = []

    async def fake_ask(session, user_id, prompt, **kwargs):
        asked.append(prompt)
        return "الصبر حبس النفس.", None

    monkeypatch.setattr("bot.handlers.assistant.ask", fake_ask)
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(8001, "كم محفلًا عند المنشاوي؟", update_id=50))
    assert asked == ["كم محفلًا عند المنشاوي؟"]


async def test_any_text_message_goes_to_ai(dp, bot, monkeypatch):
    async def fake_ask(session, user_id, prompt, **kwargs):
        assert prompt == "ما معنى الصبر؟"
        return "الصبر هو حبس النفس عن الجزع.", None

    monkeypatch.setattr("bot.handlers.assistant.ask", fake_ask)
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(8001, "ما معنى الصبر؟", update_id=9))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "الصبر" in sends[-1].text


async def test_adhkar_category_and_counter(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "ad:cats:0"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "الأذكار" in edits[-1].text
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "ad:cat:morning:0"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "الصباح" in edits[-1].text
    # extract first dhikr callback from keyboard
    markup = edits[-1].reply_markup
    dhikr_cb = None
    for row in markup.inline_keyboard:
        for b in row:
            if b.callback_data and b.callback_data.startswith("ad:dhikr:"):
                dhikr_cb = b.callback_data
                break
        if dhikr_cb:
            break
    assert dhikr_cb
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, dhikr_cb))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    inc_cb = next(
        b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row
        if b.callback_data and b.callback_data.startswith("ad:inc:")
    )
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, inc_cb))
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert answers and any("1" in (a.text or "") for a in answers)


async def test_non_owner_cannot_open_admin_panel(dp, bot):
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "adm:home"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert not edits
    assert answers and answers[-1].show_alert is True


async def test_owner_admin_panel_and_stats(dp, bot):
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "adm:home"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "لوحة المالك" in edits[-1].text
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "adm:stats"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "إحصائيات" in edits[-1].text


async def test_blocked_user_gets_ban_message(dp, bot, session_factory):
    from sqlalchemy import update
    from bot.database.models import User
    await dp.feed_update(bot, _message_update(8002, "/start"))
    async with session_factory() as s:
        await s.execute(update(User).where(User.id == 8002).values(is_banned=True, ban_reason="اختبار"))
        await s.commit()
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(8002, "/start", update_id=5))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "محظور" in sends[-1].text


async def test_tasbih_increment_persists(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import TasbihCounter
    await dp.feed_update(bot, _callback_update(8001, "m:tasbih"))
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "tb:inc"))
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert any((a.text or "").startswith("📿") for a in answers)
    async with session_factory() as s:
        c = (await s.execute(select(TasbihCounter).where(TasbihCounter.user_id == 8001, TasbihCounter.key == "subhanallah"))).scalar_one()
        assert c.count == 1 and c.total_count == 1


async def test_khatma_start_and_progress(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import Khatma
    await dp.feed_update(bot, _callback_update(8001, "ms:khatma:start"))
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "ms:khatma:inc"))
    async with session_factory() as s:
        k = (await s.execute(select(Khatma).where(Khatma.user_id == 8001, Khatma.is_active.is_(True)))).scalar_one()
        assert k.current_page == 1
        assert k.daily_target >= 1


async def test_account_delete_removes_user_data(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import User
    await dp.feed_update(bot, _message_update(8003, "/start"))
    await dp.feed_update(bot, _callback_update(8003, "ac:del_confirm"))
    await dp.feed_update(bot, _callback_update(8003, "ac:del_yes"))
    async with session_factory() as s:
        u = (await s.execute(select(User).where(User.id == 8003))).scalar_one_or_none()
        assert u is None


async def test_owner_adds_dhikr_via_wizard(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import Dhikr
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "adm:content:dhikr"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    cat_cb = next(
        b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row
        if b.callback_data and b.callback_data.startswith("adm:dcat:")
    )
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, cat_cb))
    for text in ["سبحان الله وبحمده", "رواه البخاري", "100", "ذكر عظيم"]:
        await dp.feed_update(bot, _message_update(7001, text, update_id=20))
    async with session_factory() as s:
        d = (await s.execute(select(Dhikr).where(Dhikr.text == "سبحان الله وبحمده"))).scalar_one_or_none()
        assert d is not None
        assert d.repeat_count == 100
        assert d.source == "رواه البخاري"


async def test_owner_ban_and_unban_user(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import User
    await dp.feed_update(bot, _message_update(8004, "/start"))
    await dp.feed_update(bot, _callback_update(7001, "adm:user:ban_yes:8004"))
    async with session_factory() as s:
        u = (await s.execute(select(User).where(User.id == 8004))).scalar_one()
        assert u.is_banned is True
    await dp.feed_update(bot, _callback_update(7001, "adm:user:unban_yes:8004"))
    async with session_factory() as s:
        s.expire_all()
        u = (await s.execute(select(User).where(User.id == 8004))).scalar_one()
        assert u.is_banned is False


async def test_owner_protected_from_admin_removal(dp, bot, session_factory):
    from bot.handlers.admin import admins as admins_mod
    await dp.feed_update(bot, _callback_update(7001, "adm:admins:rm:7001"))
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert any("محمي" in (a.text or "") for a in answers)


async def test_concurrent_new_user_insert_recovers_existing_row(dp, bot, session_factory, monkeypatch):
    """سباق إدراج مستخدم جديد: الصف يُنشأ بين قراءة الوسيط وإدراجه.

    الوسيط يقرأ None (قراءة قديمة)، ثم يفشل الإدراج على المفتاح الأساسي.
    المطلوب: يتراجع إلى نقطة الحفظ، يقرأ الصف الموجود، ويكمل التحديث بدل رفعه.
    """
    from sqlalchemy import select

    from bot.database.models import User
    import bot.middleware.app as app_mw

    user_id = 9101
    # التحديث المتزامن الآخر أنشأ الصف بالفعل
    async with session_factory() as s:
        s.add(User(id=user_id, username="racer", first_name="سابق", timezone="Asia/Riyadh"))
        await s.commit()

    def stale_first_read_factory():
        def _factory():
            session = session_factory()
            real_get = session.get
            state = {"first": True}

            async def get(entity, ident, **kwargs):
                if entity is User and state["first"]:
                    state["first"] = False
                    return None  # القراءة التي سبقت الإدراج الآخر
                return await real_get(entity, ident, **kwargs)

            session.get = get
            return session

        return _factory

    monkeypatch.setattr(app_mw, "get_session_factory", stale_first_read_factory)

    await dp.feed_update(bot, _message_update(user_id, "/start", update_id=77))

    async with session_factory() as s:
        rows = (await s.execute(select(User).where(User.id == user_id))).scalars().all()
    assert len(rows) == 1
    # الوسيط تابع بالصف الموجود وحدّثه ببيانات تيليجرام
    assert rows[0].first_name == "أحمد"
    assert rows[0].username == "ahmed"
    sends = [c for c in bot.session.calls if isinstance(c, (SendMessage, SendPhoto))]
    assert sends, "التحديث يجب أن يصل إلى المعالج بعد استرداد الصف"


async def test_radio_lists_all_stations(dp, bot):
    """قسم الإذاعة يعرض كل المحطات كأزرار."""
    from bot.content.radio_stations import STATIONS

    await dp.feed_update(bot, _message_update(8001, "/start", update_id=90))
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "m:radio", update_id=91))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "إذاعة" in edits[-1].text
    markup = edits[-1].reply_markup
    labels = [b.text for row in markup.inline_keyboard for b in row]
    datas = [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]
    for station in STATIONS:
        assert any(station.name in label for label in labels), station.key
        assert f"rd:st:{station.key}" in datas, station.key
    assert "menu:main" in datas


async def test_radio_station_card_has_play_url_button(dp, bot):
    """اختيار محطة يعرض اسمها ورابط تشغيل فعلي."""
    from bot.content.radio_stations import STATION_BY_KEY

    station = STATION_BY_KEY["cairo"]
    await dp.feed_update(bot, _message_update(8001, "/start", update_id=92))
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"rd:st:{station.key}", update_id=93))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    text = edits[-1].text or ""
    assert station.name in text
    assert station.region in text
    urls = [b.url for row in edits[-1].reply_markup.inline_keyboard for b in row if b.url]
    assert urls == [station.url]


async def test_radio_unknown_station_is_handled(dp, bot):
    """مفتاح محطة غير معروف لا يرفع استثناء، بل ينبّه المستخدم."""
    await dp.feed_update(bot, _message_update(8001, "/start", update_id=94))
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "rd:st:does-not-exist", update_id=95))
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert answers and answers[-1].show_alert


async def test_quran_reciter_list_groups_by_reciter(dp, bot, session_factory):
    """الفهرس الواسع: القائمة صف لكل قارئ، لا صف لكل نسخة."""
    await _seed(session_factory)
    from sqlalchemy import func, select
    from bot.database.models import Reciter
    async with session_factory() as s:
        distinct_names = (
            await s.execute(
                select(func.count(func.distinct(Reciter.name_ar))).where(Reciter.is_active.is_(True))
            )
        ).scalar_one()
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:reciters:0"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    buttons = [b for row in edits[-1].reply_markup.inline_keyboard for b in row]
    groups = [b for b in buttons if b.callback_data and b.callback_data.startswith("q:rgrp:")]
    assert len(groups) == 8
    assert not [b for b in buttons if b.callback_data and b.callback_data.startswith("q:reciter:")]
    assert [b.text for b in buttons if b.callback_data == "noop"][0] == f"1/{-(-distinct_names // 8)}"
    last_page = -(-distinct_names // 8) - 1
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"q:reciters:{last_page}"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and edits[-1].text


async def test_quran_reciter_group_opens_copies(dp, bot, session_factory):
    await _seed(session_factory)
    from sqlalchemy import func, select
    from bot.database.models import Reciter
    async with session_factory() as s:
        rows = (
            await s.execute(
                select(Reciter.name_ar, func.count(Reciter.id))
                .where(Reciter.is_active.is_(True))
                .group_by(Reciter.name_ar)
                .order_by(func.count(Reciter.id).desc(), Reciter.name_ar)
            )
        ).all()
        multi_name, multi_count = rows[0]
        single_name = rows[-1][0]
        anchor_multi = (
            await s.execute(select(Reciter.id).where(Reciter.name_ar == multi_name).order_by(Reciter.id))
        ).scalars().first()
        anchor_single = (
            await s.execute(select(Reciter.id).where(Reciter.name_ar == single_name).order_by(Reciter.id))
        ).scalars().first()
    assert multi_count > 1
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"q:rgrp:{anchor_multi}"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "النسخ المتاحة" in edits[-1].text
    copies = {
        b.callback_data
        for row in edits[-1].reply_markup.inline_keyboard
        for b in row
        if b.callback_data and b.callback_data.startswith("q:reciter:")
    }
    assert len(copies) == multi_count
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"q:rgrp:{anchor_single}"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "الرواية" in edits[-1].text and "عدد السور المتاحة" in edits[-1].text


async def test_quran_partial_reciter_detail_keeps_its_text(dp, bot, session_factory):
    """قارئ بسور جزئية يعرض اسمه وروايته وعدده، لا سطر العدد وحده."""
    await _seed(session_factory)
    from sqlalchemy import select
    from bot.content.seed_reciters_catalog import CATALOG_PARTIAL_SURAHS
    from bot.database.models import Reciter
    slug = next(iter(CATALOG_PARTIAL_SURAHS))
    async with session_factory() as s:
        reciter = (await s.execute(select(Reciter).where(Reciter.slug == slug))).scalar_one()
        rid, name_ar = reciter.id, reciter.name_ar
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"q:reciter:{rid}:0"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    text = edits[-1].text
    assert name_ar in text and "الرواية" in text and "عدد السور المتاحة" in text


async def test_quran_long_surah_failure_tells_the_user_why(dp, bot, session_factory, monkeypatch):
    """السورة الطويلة: تظهر رسالة «جارٍ التجهيز»، وعند الفشل سبب مفهوم لا خطأ عام."""
    await _seed(session_factory)
    from sqlalchemy import select
    from bot.database.models import Reciter
    from bot.services import actions_service
    async with session_factory() as s:
        reciter = (await s.execute(select(Reciter).where(Reciter.slug == "minshawi"))).scalar_one_or_none()
        if reciter is None:
            reciter = (await s.execute(select(Reciter).limit(1))).scalar_one()
        rid = reciter.id

    async def fake_head(url):
        return 131_473_974

    async def fake_prepare(url):
        raise actions_service.AudioPrepError(
            "التلاوة أطول من أن تُرسل على تيليجرام (الحد 50 ميجابايت) حتى بعد الضغط."
        )

    monkeypatch.setattr(actions_service, "_head_size", fake_head)
    monkeypatch.setattr(actions_service, "prepare_audio_source", fake_prepare)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"q:play:{rid}:2"))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert any("جارٍ تجهيزها" in (m.text or "") for m in sends)
    # الـ callback يُجاب مرة واحدة قبل التجهيز الطويل، فلا يمكن إظهار تنبيه بعده،
    # فيصل السبب كرسالة في المحادثة يقرأها المستخدم بدل تنبيه يضيع.
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert len(answers) == 1 and not answers[0].show_alert
    assert any("50 ميجابايت" in (m.text or "") for m in sends)


async def _enable_ads(session_factory, enabled=True, text="مكتبة النور — مصاحف وهدايا"):
    from bot.database.models import Ad, AppSetting
    async with session_factory() as s:
        s.add(AppSetting(key="ads_enabled", value={"enabled": enabled}))
        ad = Ad(text=text, url="https://example.test/noor", is_active=True)
        s.add(ad)
        await s.commit()
        return ad.id


async def test_menu_shows_one_sponsored_line_then_holds_it_back(dp, bot, session_factory):
    ad_id = await _enable_ads(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "menu:main"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    text = edits[-1].text
    assert "رعاية" in text and "مكتبة النور" in text
    buttons = [b for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert any(b.callback_data == f"ad:go:{ad_id}" for b in buttons)
    # ظهور واحد مسجّل
    from sqlalchemy import select
    from bot.database.models import Ad
    async with session_factory() as s:
        ad = (await s.execute(select(Ad).where(Ad.id == ad_id))).scalar_one()
        assert ad.impressions == 1
    # فتح القائمة مرة أخرى بعد قليل: لا سطر جديد (حد نصف الساعة)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "menu:main", update_id=41))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "رعاية" not in edits[-1].text


async def test_menu_has_no_ad_when_switch_is_off(dp, bot, session_factory):
    await _enable_ads(session_factory, enabled=False)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "menu:main"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "رعاية" not in edits[-1].text


async def test_menu_has_no_ad_before_any_ad_exists(dp, bot, session_factory):
    from bot.database.models import AppSetting
    async with session_factory() as s:
        s.add(AppSetting(key="ads_enabled", value={"enabled": True}))
        await s.commit()
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "menu:main"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "رعاية" not in edits[-1].text


async def test_religious_screens_never_show_the_ad(dp, bot, session_factory):
    await _seed(session_factory)
    await _enable_ads(session_factory)
    for data in ["m:quran", "m:mushaf", "m:adhkar", "m:hadith", "m:prayer", "q:reciters:0"]:
        bot.session.calls.clear()
        await dp.feed_update(bot, _callback_update(8001, data))
        edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
        sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
        texts = [m.text or "" for m in edits] + [m.text or "" for m in sends]
        assert texts, data
        assert not any("رعاية" in t for t in texts), data


async def test_ad_click_counts_and_opens_the_link(dp, bot, session_factory):
    ad_id = await _enable_ads(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"ad:go:{ad_id}"))
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert answers and answers[-1].url == "https://example.test/noor"
    from sqlalchemy import select
    from bot.database.models import Ad
    async with session_factory() as s:
        ad = (await s.execute(select(Ad).where(Ad.id == ad_id))).scalar_one()
        assert ad.clicks == 1


async def test_owner_ad_panel_and_add_flow(dp, bot, session_factory):
    await dp.feed_update(bot, _message_update(7001, "/start"))
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "adm:revenue", update_id=61))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "الإعلانات في بوت محتوى ديني" in edits[-1].text
    assert any(
        b.callback_data == "adm:ads:list"
        for row in edits[-1].reply_markup.inline_keyboard for b in row
    )
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "adm:ads:list", update_id=62))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "لا توجد إعلانات بعد" in edits[-1].text
    # إضافة إعلان: النص ثم الرابط
    await dp.feed_update(bot, _callback_update(7001, "adm:ads:new", update_id=63))
    await dp.feed_update(bot, _message_update(7001, "مكتبة النور — مصاحف وهدايا", update_id=64))
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(7001, "https://example.test/noor", update_id=65))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert any("أُضيف الإعلان" in (m.text or "") for m in sends)
    from sqlalchemy import select
    from bot.database.models import Ad
    async with session_factory() as s:
        ad = (await s.execute(select(Ad))).scalars().first()
        assert ad is not None and ad.is_active and ad.text.startswith("مكتبة النور")


async def test_research_section_shows_points_and_invite_link(dp, bot, session_factory):
    await dp.feed_update(bot, _message_update(8001, "/start", update_id=71))
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "m:research", update_id=72))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    text = edits[-1].text
    assert "نقاطك" in text and "تكلفة الملف: 60" in text
    assert "start=ref_8001" in text


async def test_research_deep_link_credits_the_inviter_once(dp, bot, session_factory):
    from sqlalchemy import func, select
    from bot.database.models import PointsEntry, User
    async with session_factory() as s:
        s.add(User(id=8009, first_name="الداعي"))
        await s.commit()
    await dp.feed_update(bot, _message_update(8010, "/start ref_8009", update_id=73))
    await dp.feed_update(bot, _message_update(8010, "/start ref_8009", update_id=74))
    async with session_factory() as s:
        count = (
            await s.execute(
                select(func.count(PointsEntry.id)).where(
                    PointsEntry.user_id == 8009, PointsEntry.reason == "referral"
                )
            )
        ).scalar_one()
        deltas = (
            await s.execute(select(PointsEntry.delta).where(PointsEntry.user_id == 8009))
        ).scalars().all()
    assert count == 1 and list(deltas) == [30]


async def test_research_generation_sends_a_docx(dp, bot, session_factory, monkeypatch):
    from aiogram.methods import SendDocument

    from bot.database.models import PointsEntry
    from bot.services import research_service

    async with session_factory() as s:
        s.add(PointsEntry(user_id=8001, delta=120, reason="grant", note="رصيد اختبار"))
        await s.commit()

    async def fake_generate(topic, subject, pages, on_progress=None):
        return {
            "title": "أثر الطاقة المتجددة في مصر",
            "intro": "مقدمة.",
            "sections": [{"heading": "الطاقة الشمسية", "body": "نص."}],
            "conclusion": "خاتمة.",
            "sources": [{"title": "كتاب العلوم", "publisher": "الوزارة", "url": ""}],
            "pages": pages,
        }

    monkeypatch.setattr(research_service, "generate", fake_generate)
    await dp.feed_update(bot, _message_update(8001, "/start", update_id=75))
    await dp.feed_update(bot, _callback_update(8001, "res:new", update_id=76))
    await dp.feed_update(bot, _message_update(8001, "أثر الطاقة المتجددة في مصر", update_id=77))
    await dp.feed_update(bot, _message_update(8001, "العلوم", update_id=78))
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(8001, "5", update_id=79))
    docs = [c for c in bot.session.calls if isinstance(c, SendDocument)]
    assert docs, "لم يُرسل أي ملف"
    from sqlalchemy import select
    from bot.database.models import ResearchDoc
    async with session_factory() as s:
        row = (
            await s.execute(select(ResearchDoc).where(ResearchDoc.user_id == 8001))
        ).scalars().first()
        assert row is not None and row.status == "ok" and row.cost == 60


async def test_owner_can_grant_points_to_a_user(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import PointsEntry, User
    async with session_factory() as s:
        s.add(User(id=8020, first_name="طالب", username="student20"))
        await s.commit()
    await dp.feed_update(bot, _message_update(7001, "/start", update_id=81))
    await dp.feed_update(bot, _callback_update(7001, "adm:points", update_id=82))
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(7001, "@student20", update_id=83))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert any("رصيده الآن" in (m.text or "") for m in sends)
    await dp.feed_update(bot, _message_update(7001, "150", update_id=84))
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(7001, "مكافأة حفظ", update_id=85))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert any("مُنح 150" in (m.text or "") for m in sends)
    async with session_factory() as s:
        entry = (
            await s.execute(select(PointsEntry).where(PointsEntry.user_id == 8020))
        ).scalars().first()
        assert entry is not None and entry.reason == "grant" and entry.delta == 150


async def test_minshawi_hub_offers_the_mahafil_section(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:minshawi"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    callbacks = [b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert "q:mahafil:minshawi:0" in callbacks
    assert "محافل" in edits[-1].text


def _audio_update(user_id: int, file_id: str, unique_id: str, caption: str | None = None,
                  file_name: str | None = None, update_id: int = 200) -> Update:
    from aiogram.types import Audio
    return Update(
        update_id=update_id,
        message=Message(
            message_id=50,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=TgUser(id=user_id, is_bot=False, first_name="عمر"),
            audio=Audio(
                file_id=file_id,
                file_unique_id=unique_id,
                duration=90,
                file_name=file_name,
            ),
            caption=caption,
        ),
    )


async def test_owner_imports_audio_and_it_appears_in_the_section(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _audio_update(7001, "FILE-1", "UNIQ-1", caption="سورة يوسف كاملة"))
    from bot.handlers import mahafil as mahafil_handlers
    await mahafil_handlers.flush_batch(7001)
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "أُضيف" in (sends[-1].text or "")
    from sqlalchemy import select as _select
    from bot.database.models import MahfilRecording as _MR
    async with session_factory() as _s:
        row = (await _s.execute(_select(_MR))).scalar_one()
    assert "سورة يوسف" in row.title

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahafil:minshawi:0", update_id=201))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "عدد المحافل" in edits[-1].text
    # بلا وسم: يظهر تحت «غير مصنّف»، ثم سورة يوسف، ثم العنصر نفسه
    sections = [
        b.callback_data
        for row in edits[-1].reply_markup.inline_keyboard
        for b in row
        if (b.callback_data or "").startswith("q:mahfil:sec:")
    ]
    assert "q:mahfil:sec:minshawi:unsorted:0" in sections

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:sec:minshawi:unsorted:0", update_id=2011))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    surah_labels = [b.text for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert any("سورة يوسف" in x for x in surah_labels), surah_labels

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:surah:minshawi:unsorted:12:0", update_id=2012))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    play = [
        b.callback_data
        for row in edits[-1].reply_markup.inline_keyboard
        for b in row
        if (b.callback_data or "").startswith("q:mahfil:play:")
    ]
    assert len(play) == 1


async def test_non_owner_import_is_refused(dp, bot, session_factory):
    from sqlalchemy import func, select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _audio_update(8001, "FILE-2", "UNIQ-2", caption="سورة يوسف"))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "للمالك" in (sends[-1].text or "")
    async with session_factory() as s:
        total = (await s.execute(select(func.count(MahfilRecording.id)))).scalar_one()
    assert total == 0


async def test_repeat_import_reports_known_without_duplicating(dp, bot, session_factory):
    from sqlalchemy import func, select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    from bot.handlers import mahafil as mahafil_handlers
    await dp.feed_update(bot, _audio_update(7001, "FILE-3", "UNIQ-3", caption="سورة يوسف"))
    await mahafil_handlers.flush_batch(7001)
    bot.session.calls.clear()
    await dp.feed_update(bot, _audio_update(7001, "FILE-3b", "UNIQ-3", caption="سورة يوسف", update_id=202))
    await mahafil_handlers.flush_batch(7001)
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "موجود من قبل" in (sends[-1].text or "")
    async with session_factory() as s:
        total = (await s.execute(select(func.count(MahfilRecording.id)))).scalar_one()
    assert total == 1


async def _add_recordings(session_factory, count: int) -> None:
    from bot.database.models import MahfilRecording
    async with session_factory() as s:
        for i in range(count):
            s.add(MahfilRecording(
                file_unique_id=f"P-{i}",
                file_id=f"PF-{i}",
                title=f"تلاوة رقم {i + 1}",
                media_kind="audio",
            ))
        await s.commit()


async def _add_grouped(session_factory):
    """بيانات مصنّفة: قسم ثم سورة، لعناصر التصفح والبحث."""
    from bot.database.models import MahfilRecording
    spec = [
        ("A1", "hafalat", 2, 183, "سورة البقرة ١٨٣–١٨٩"),
        ("A2", "hafalat", 2, 255, "سورة البقرة ٢٥٥"),
        ("A3", "hafalat", 12, 1, "سورة يوسف ١"),
        ("A4", "radio", 12, 1, "سورة يوسف — إذاعي"),
        ("A5", "video", 18, 1, "سورة الكهف مرئية"),
        ("A6", "unsorted", None, None, "تلاوة بلا عنوان"),
    ]
    async with session_factory() as s:
        for unique, section, surah, ayah, title in spec:
            s.add(MahfilRecording(
                file_unique_id=unique,
                file_id=f"F-{unique}",
                title=title,
                media_kind="audio",
                section=section,
                surah_number=surah,
                ayah_from=ayah,
            ))
        await s.commit()
        # فهرس السور يُبنى عند التشغيل، وهنا نبنيه صراحةً كما يفعل التشغيل
        from bot.services import mahafil_service as _svc
        await _svc.reindex_surahs(s)
        await s.commit()


async def test_mahafil_sections_list_shows_counts(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahafil:minshawi:0", update_id=400))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    labels = [b.text for row in edits[-1].reply_markup.inline_keyboard for b in row]
    callbacks = [b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert any("محافل وتلاوات خارجية (3)" in x for x in labels), labels
    assert any("التلاوات الإذاعية (1)" in x for x in labels)
    assert any("غير مصنّف (1)" in x for x in labels)
    assert "q:mahfil:sec:minshawi:hafalat:0" in callbacks
    assert "q:mahfil:find:minshawi" in callbacks


async def test_mahafil_surahs_inside_a_section(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:sec:minshawi:hafalat:0", update_id=401))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    labels = [b.text for row in edits[-1].reply_markup.inline_keyboard for b in row]
    callbacks = [b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert any("سورة البقرة (2)" in x for x in labels), labels
    assert any("سورة يوسف (1)" in x for x in labels)
    assert "q:mahfil:surah:minshawi:hafalat:2:0" in callbacks


async def test_mahafil_items_inside_a_surah(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:surah:minshawi:hafalat:2:0", update_id=402))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits
    play = [b for row in edits[-1].reply_markup.inline_keyboard for b in row
            if (b.callback_data or "").startswith("q:mahfil:play:")]
    assert len(play) == 2
    # المالك يرى أدوات تصحيح القسم
    callbacks = [b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert any((c or "").startswith("q:mahfil:mv:s:") for c in callbacks)
    assert any((c or "").startswith("q:mahfil:mvi:") for c in callbacks)


async def test_search_by_surah_name_without_diacritics(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:find", update_id=403))
    answers = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert answers and "اسم السورة" in (answers[-1].text or "")

    bot.session.calls.clear()
    # بلا تشكيل وبهاء بدل تاء مربوطة
    await dp.feed_update(bot, _message_update(7001, "البقره", update_id=404))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends, "لم تُعرض نتائج البحث"
    text = sends[-1].text or ""
    assert "البقرة" in text and "2" in text
    play = [b for row in sends[-1].reply_markup.inline_keyboard for b in row
            if (b.callback_data or "").startswith("q:mahfil:play:")]
    assert len(play) == 2


async def test_search_finds_a_surah_across_sections(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_grouped(session_factory)
    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:find", update_id=405))
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(7001, "يوسف", update_id=406))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    labels = [b.text for row in sends[-1].reply_markup.inline_keyboard for b in row]
    assert any("الإذاعية" in x for x in labels), labels  # عنصر من قسم آخر


async def test_owner_moves_a_whole_surah(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    await _add_grouped(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(
        bot, _callback_update(7001, "q:mahfil:set:s:minshawi:hafalat:2:radio", update_id=407)
    )
    async with session_factory() as s:
        rows = list((await s.execute(select(MahfilRecording).where(
            MahfilRecording.surah_number == 2))).scalars().all())
    assert {r.section for r in rows} == {"radio"}


async def test_owner_moves_a_single_item(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    await _add_grouped(session_factory)
    async with session_factory() as s:
        row = (await s.execute(select(MahfilRecording).where(
            MahfilRecording.file_unique_id == "A1"))).scalar_one()
        rid = row.id
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, f"q:mahfil:set:i:{rid}:video", update_id=408))
    async with session_factory() as s:
        row = await s.get(MahfilRecording, rid)
        assert row.section == "video"


async def test_non_owner_cannot_move_items(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    await _add_grouped(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(
        bot, _callback_update(8001, "q:mahfil:set:s:minshawi:hafalat:2:radio", update_id=409)
    )
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert answers and "للمالك" in (answers[-1].text or "")
    async with session_factory() as s:
        rows = list((await s.execute(select(MahfilRecording).where(
            MahfilRecording.surah_number == 2))).scalars().all())
    assert {r.section for r in rows} == {"hafalat"}


async def test_mahfil_play_sends_the_stored_reference(dp, bot, session_factory):
    await _seed(session_factory)
    await _add_recordings(session_factory, 1)
    from bot.database.models import MahfilRecording
    async with session_factory() as s:
        row = (await s.execute(__import__("sqlalchemy").select(MahfilRecording))).scalar_one()
        rid = row.id
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, f"q:mahfil:play:{rid}", update_id=205))
    sends = [c for c in bot.session.calls if isinstance(c, SendAudio)]
    assert sends and sends[-1].audio == "PF-0"


class _RejectingAudioSession(FakeSession):
    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, SendAudio):
            from aiogram.exceptions import TelegramBadRequest
            self.calls.append(method)
            raise TelegramBadRequest(method=method, message="Bad Request: wrong file identifier")
        return await super().make_request(bot, method, timeout=timeout)


async def test_rejected_reference_is_marked_for_reimport(dp, session_factory):
    from aiogram import Bot
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from sqlalchemy import select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    await _add_recordings(session_factory, 1)
    async with session_factory() as s:
        row = (await s.execute(select(MahfilRecording))).scalar_one()
        rid = row.id
    abot = Bot(
        token="123456:TESTTOKEN",
        session=_RejectingAudioSession(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    await dp.feed_update(abot, _callback_update(7001, f"q:mahfil:play:{rid}", update_id=206))
    sends = [c for c in abot.session.calls if isinstance(c, SendMessage)]
    assert sends and "أعد توجيه" in (sends[-1].text or "")
    async with session_factory() as s:
        row = await s.get(MahfilRecording, rid)
        assert row.needs_reimport is True and row.file_id == ""


async def test_owner_can_clear_mahafil(dp, bot, session_factory):
    from sqlalchemy import func, select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    await _add_recordings(session_factory, 2)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:clear", update_id=207))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "سيُحذف كل المحافل" in (sends[-1].text or "")

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:clear:yes", update_id=208))
    async with session_factory() as s:
        total = (await s.execute(select(func.count(MahfilRecording.id)))).scalar_one()
    assert total == 0


async def test_owner_exports_the_imported_recordings(dp, bot, session_factory):
    from aiogram.methods import SendDocument

    await _seed(session_factory)
    await _add_recordings(session_factory, 2)
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(7001, "/mahfil_export", update_id=350))
    docs = [c for c in bot.session.calls if isinstance(c, SendDocument)]
    assert docs, "لم يُرسل ملف التصدير"
    assert "تصدير المحافل" in (docs[-1].caption or "")
    assert "2" in (docs[-1].caption or "")


async def test_non_owner_cannot_export(dp, bot, session_factory):
    from aiogram.methods import SendDocument

    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(8001, "/mahfil_export", update_id=351))
    assert not [c for c in bot.session.calls if isinstance(c, SendDocument)]
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "للمالك" in (sends[-1].text or "")

async def test_non_owner_cannot_clear_mahafil(dp, bot, session_factory):
    from sqlalchemy import func, select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    await _add_recordings(session_factory, 1)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:mahfil:clear:yes", update_id=209))
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert answers and "للمالك" in (answers[-1].text or "")
    async with session_factory() as s:
        total = (await s.execute(select(func.count(MahfilRecording.id)))).scalar_one()
    assert total == 1




async def test_bulk_import_sends_one_summary_with_counts(dp, bot, session_factory):
    from bot.handlers import mahafil as mahafil_handlers
    await _seed(session_factory)
    bot.session.calls.clear()
    for i in range(3):
        await dp.feed_update(bot, _audio_update(7001, f"B-{i}", f"BU-{i}", caption=f"سورة يوسف {i}", update_id=300 + i))
    await dp.feed_update(bot, _audio_update(7001, "B-0", "BU-0", caption="سورة يوسف 0", update_id=310))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends == []  # لا ردّ لكل عنصر أثناء الدفعة
    await mahafil_handlers.flush_batch(7001)
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert len(sends) == 1, [m.text for m in sends]
    text = sends[0].text or ""
    assert "أُضيف: <b>3</b>" in text
    assert "موجود من قبل: <b>1</b>" in text


async def test_caption_is_parsed_into_surah_section_and_tags(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    caption = (
        "١- سورة البقرة ١٨٣-١٨٩ — الأقصى ١٩٦٤\n"
        "الشيخ محمد صديق المنشاوي\n"
        "من مجموعة المحافل الخارجية #محافل #الأقصى\n"
        "الحجم: ٢٥ ميجابايت"
    )
    await dp.feed_update(bot, _audio_update(7001, "C-1", "CU-1", caption=caption))
    async with session_factory() as s:
        row = (await s.execute(select(MahfilRecording))).scalar_one()
    assert row.surah_number == 2
    assert (row.ayah_from, row.ayah_to) == (183, 189)
    assert row.section == "hafalat"
    assert "محافل" in row.hashtags
    assert "البقرة" in row.title


async def test_default_section_command_steers_bulk_import(dp, bot, session_factory):
    from sqlalchemy import select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    await dp.feed_update(bot, _message_update(7001, "/mahfil_section hafalat", update_id=320))
    await dp.feed_update(bot, _audio_update(7001, "D-1", "DU-1", caption="سورة يوسف", update_id=321))
    async with session_factory() as s:
        row = (await s.execute(select(MahfilRecording))).scalar_one()
    assert row.section == "hafalat"


async def test_unknown_default_section_is_refused(dp, bot, session_factory):
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(7001, "/mahfil_section nonsense", update_id=322))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "قسم غير معروف" in (sends[-1].text or "")


async def test_video_import_is_stored_and_sent_by_reference(dp, bot, session_factory):
    from aiogram.types import Video
    from sqlalchemy import select
    from bot.database.models import MahfilRecording

    await _seed(session_factory)
    update = Update(
        update_id=330,
        message=Message(
            message_id=60,
            date=datetime.now(timezone.utc),
            chat=Chat(id=7001, type="private"),
            from_user=TgUser(id=7001, is_bot=False, first_name="عمر"),
            video=Video(file_id="VID-1", file_unique_id="VU-1", duration=60, width=640, height=360),
            caption="سورة الفجر مرئية #فيديو",
        ),
    )
    await dp.feed_update(bot, update)
    async with session_factory() as s:
        row = (await s.execute(select(MahfilRecording))).scalar_one()
        rid = row.id
    assert row.media_kind == "video" and row.section == "video"
    from aiogram.methods import SendVideo
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, f"q:mahfil:play:{rid}", update_id=331))
    sends = [c for c in bot.session.calls if isinstance(c, SendVideo)]
    assert sends and sends[-1].video == "VID-1"


async def test_photo_import_is_skipped_with_a_reason(dp, bot, session_factory):
    from aiogram.types import PhotoSize
    from bot.handlers import mahafil as mahafil_handlers

    await _seed(session_factory)
    update = Update(
        update_id=340,
        message=Message(
            message_id=61,
            date=datetime.now(timezone.utc),
            chat=Chat(id=7001, type="private"),
            from_user=TgUser(id=7001, is_bot=False, first_name="عمر"),
            photo=[PhotoSize(file_id="PH-1", file_unique_id="PU-1", width=100, height=100)],
        ),
    )
    bot.session.calls.clear()
    await dp.feed_update(bot, update)
    await mahafil_handlers.flush_batch(7001)
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "تُخطّي" in (sends[-1].text or "")
    assert "صور" in (sends[-1].text or "")


# ---------------------------------------------------------------------------
# إرسال التلاوات: إجابة الـ callback قبل التجهيز، وذاكرة file_id
# ---------------------------------------------------------------------------

async def _reciter_id(session_factory, slug: str) -> int:
    from sqlalchemy import select
    from bot.database.models import Reciter
    async with session_factory() as s:
        row = (await s.execute(select(Reciter).where(Reciter.slug == slug))).scalar_one()
        return row.id


def _big_audio_patches(monkeypatch):
    """يجعل كل تلاوة تبدو أكبر من حد تيليجرام، بلا شبكة ولا ffmpeg."""
    from bot.services import actions_service

    prepared: list[str] = []

    async def fake_head(url):
        return actions_service.SAFE_AUDIO_BYTES + 1

    async def fake_prepare(url):
        prepared.append(url)
        return "https://cdn.example/audio.mp3", None, False

    monkeypatch.setattr(actions_service, "_head_size", fake_head)
    monkeypatch.setattr(actions_service, "prepare_audio_source", fake_prepare)
    return prepared


async def test_surah_audio_answers_callback_before_preparing(dp, bot, session_factory, monkeypatch):
    """الإجابة تأتي مرة واحدة وقبل الإرسال، فلا تصبح قديمة بعد دقائق ffmpeg."""
    await _seed(session_factory)
    rid = await _reciter_id(session_factory, "minshawi")
    _big_audio_patches(monkeypatch)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"q:play:{rid}:1", update_id=95))
    names = [type(c).__name__ for c in bot.session.calls]
    assert "SendAudio" in names
    assert names.count("AnswerCallbackQuery") == 1, names
    assert names.index("AnswerCallbackQuery") < names.index("SendAudio")
    # رسالة "جارٍ تجهيزها" تُحذف بعد الإرسال
    assert "DeleteMessage" in names, names


async def test_surah_audio_reuses_cached_file_id(dp, session_factory, monkeypatch):
    """الطلب الثاني يُرسل بمعرّف الملف المحفوظ: بلا تجهيز ولا رفع."""
    from aiogram import Bot
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from bot.database.models import SurahAudioCache

    await _seed(session_factory)
    rid = await _reciter_id(session_factory, "minshawi")
    async with session_factory() as s:
        s.add(SurahAudioCache(reciter_slug="minshawi", surah_number=1, file_id="CACHED-FILE-ID"))
        await s.commit()

    from bot.services import actions_service

    async def boom(*args, **kwargs):
        raise AssertionError("يجب ألا يُجهَّز الصوت عند وجود معرّف محفوظ")

    monkeypatch.setattr(actions_service, "_head_size", boom)
    monkeypatch.setattr(actions_service, "prepare_audio_source", boom)

    abot = Bot(
        token="123456:TESTTOKEN",
        session=FakeSession(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    await dp.feed_update(abot, _callback_update(8001, f"q:play:{rid}:1", update_id=96))
    sends = [c for c in abot.session.calls if isinstance(c, SendAudio)]
    assert sends and sends[-1].audio == "CACHED-FILE-ID"


class _AudioSession(FakeSession):
    """جلسة تحاكي تيليجرام في إرسال الصوت: تعيد Message بملف، أو ترفض معرّفًا."""

    def __init__(self, file_id: str = "NEW-FILE-ID", reject: str | None = None):
        super().__init__()
        self.file_id = file_id
        self.reject = reject

    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, SendAudio):
            self.calls.append(method)
            if self.reject is not None and method.audio == self.reject:
                from aiogram.exceptions import TelegramBadRequest
                raise TelegramBadRequest(method=method, message="Bad Request: wrong file identifier")
            from aiogram.types import Audio
            return Message(
                message_id=900 + len(self.calls),
                date=datetime.now(timezone.utc),
                chat=Chat(id=8001, type="private"),
                audio=Audio(file_id=self.file_id, file_unique_id="uniq", duration=30),
            )
        return await super().make_request(bot, method, timeout=timeout)


def _audio_bot(session: _AudioSession):
    from aiogram import Bot
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    return Bot(
        token="123456:TESTTOKEN",
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


async def test_surah_audio_saves_file_id_for_the_next_request(dp, session_factory, monkeypatch):
    from sqlalchemy import select
    from bot.database.models import SurahAudioCache

    await _seed(session_factory)
    rid = await _reciter_id(session_factory, "minshawi")
    _big_audio_patches(monkeypatch)
    abot = _audio_bot(_AudioSession(file_id="FRESH-ID"))
    await dp.feed_update(abot, _callback_update(8001, f"q:play:{rid}:1", update_id=97))
    async with session_factory() as s:
        row = (
            await s.execute(
                select(SurahAudioCache).where(
                    SurahAudioCache.reciter_slug == "minshawi",
                    SurahAudioCache.surah_number == 1,
                )
            )
        ).scalar_one_or_none()
    assert row is not None and row.file_id == "FRESH-ID"


async def test_surah_audio_forgets_a_rejected_file_id(dp, session_factory, monkeypatch):
    from sqlalchemy import select
    from bot.database.models import SurahAudioCache

    await _seed(session_factory)
    rid = await _reciter_id(session_factory, "minshawi")
    async with session_factory() as s:
        s.add(SurahAudioCache(reciter_slug="minshawi", surah_number=1, file_id="STALE-ID"))
        await s.commit()
    prepared = _big_audio_patches(monkeypatch)
    abot = _audio_bot(_AudioSession(file_id="FRESH-ID", reject="STALE-ID"))
    await dp.feed_update(abot, _callback_update(8001, f"q:play:{rid}:1", update_id=98))
    # المعرّف القديم رُفض، فجرى التجهيز من جديد وأُرسلت التلاوة فعلًا
    assert prepared, "لم يُعد تجهيز الصوت بعد رفض المعرّف المحفوظ"
    sends = [c for c in abot.session.calls if isinstance(c, SendAudio)]
    assert len(sends) == 2 and sends[-1].audio != "STALE-ID"
    async with session_factory() as s:
        row = (
            await s.execute(
                select(SurahAudioCache).where(
                    SurahAudioCache.reciter_slug == "minshawi",
                    SurahAudioCache.surah_number == 1,
                )
            )
        ).scalar_one_or_none()
    assert row is not None and row.file_id == "FRESH-ID"


async def test_empty_mahafil_section_explains_itself(dp, bot, session_factory):
    """قبل أي استيراد: قسم فاضٍ برسالة واضحة، بلا خطأ ولا أدوات مالك لغيره."""
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(7001, "q:mahafil:minshawi:0", update_id=360))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits, "لم يُعرض قسم المحافل"
    assert "لا توجد محافل بعد" in edits[-1].text
    assert "وجّه" in edits[-1].text  # تلميح الاستيراد للمالك

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:mahafil:minshawi:0", update_id=361))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "لا توجد محافل بعد" in edits[-1].text
    callbacks = [b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert "q:mathil:clear" not in callbacks and "q:mahfil:clear" not in callbacks


async def test_search_finds_a_recording_by_its_second_surah(dp, bot, session_factory):
    """تسجيل يبدأ بالفاتحة ويمرّ بالبقرة: يُوجد بالبحث بكليهما."""
    from bot.database.models import MahfilRecording
    from bot.services import mahafil_service as svc

    await _seed(session_factory)
    async with session_factory() as s:
        s.add(MahfilRecording(
            file_unique_id="M1",
            file_id="MF-1",
            title="01-الفاتحة البقرة من 1 الى 29 الاذاعة المصرية 5-11-1955م",
            media_kind="audio",
            section="radio",
            surah_number=1,
            ayah_from=5,
            ayah_to=11,
        ))
        await s.commit()
    async with session_factory() as s:
        await svc.reindex_surahs(s)
        await s.commit()

    await dp.feed_update(bot, _callback_update(7001, "q:mahfil:find", update_id=420))
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(7001, "البقرة", update_id=421))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends, "لم تُعرض نتائج البحث"
    assert "البقرة" in (sends[-1].text or "")
    play = [b for row in sends[-1].reply_markup.inline_keyboard for b in row
            if (b.callback_data or "").startswith("q:mahfil:play:")]
    assert len(play) == 1
