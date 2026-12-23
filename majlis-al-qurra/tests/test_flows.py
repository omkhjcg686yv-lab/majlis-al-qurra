"""اختبارات تدفق حقيقية عبر Dispatcher مع جلسة Bot وهمية (بدون شبكة) وSQLite مؤقتة."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, SendPhoto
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
            return Message(
                message_id=100 + len(self.calls),
                date=datetime.now(timezone.utc),
                chat=Chat(id=int(chat_id), type="private"),
                text=getattr(method, "text", None) or getattr(method, "caption", None),
            )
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
    assert any("القرآن الكريم" in x for x in labels)
    assert any("المصحف الشريف" in x for x in labels)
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
    answers = [c for c in bot.session.calls if isinstance(c, AnswerCallbackQuery)]
    assert answers and answers[-1].show_alert
    assert "50 ميجابايت" in (answers[-1].text or "")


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
