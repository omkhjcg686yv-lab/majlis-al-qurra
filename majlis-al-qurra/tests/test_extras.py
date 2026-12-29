"""اختبارات قسم «المزيد» (44 إضافة) وقسم الحرم المكي بعد إضافة فيديوهات القناة."""
from __future__ import annotations

from sqlalchemy import select

from bot.content.seed_haram import HARAM_VIDEOS
from bot.database.models import HaramMedia, PointsEntry, User
from tests.test_flows import (  # noqa: F401
    _callback_update,
    _message_update,
    _seed,
    bot,
    dp,
    shared_dp,
)


async def test_more_hub_opens_with_buttons(dp, bot):
    from aiogram.methods import EditMessageText
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "m:more"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "المزيد" in edits[-1].text
    cbs = [
        b.callback_data
        for row in edits[-1].reply_markup.inline_keyboard
        for b in row
        if b.callback_data
    ]
    assert "x:home:1" in cbs
    assert len(cbs) >= 12


async def test_static_content_pages(dp, bot):
    from aiogram.methods import EditMessageText
    cases = {
        "x:art:tajweed:0": "التجويد",
        "x:art:ramadan:0": "رمضان",
        "x:art:hisn:0": "حصن المسلم",
        "x:art:prophets:0": "الأنبياء",
        "x:art:seerah:0": "السيرة",
        "x:art:sahaba:0": "صحابة",
        "x:art:mothers:0": "المؤمنين",
        "x:asma:0": "الحسنى",
        "x:surahs:0": "الفاتحة",
        "x:shortduas:0": "أدعية",
        "x:dua_random": "🤲",
        "x:badges": "إنجازاتي",
    }
    for cb, needle in cases.items():
        bot.session.calls.clear()
        await dp.feed_update(bot, _callback_update(8001, cb))
        edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
        assert edits, f"no edit for {cb}"
        assert needle in edits[-1].text, f"{needle} missing for {cb}"


async def test_random_hadith_and_dhikr(dp, bot, session_factory):
    from aiogram.methods import EditMessageText
    await _seed(session_factory)
    for cb in ("x:hadith_random", "x:dhikr_random"):
        bot.session.calls.clear()
        await dp.feed_update(bot, _callback_update(8001, cb))
        edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
        assert edits and len(edits[-1].text) > 10


async def test_prayer_tracker_persists(dp, bot, session_factory):
    from aiogram.methods import EditMessageText
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "x:pt:t:fajr"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "1/5" in edits[-1].text
    async with session_factory() as s:
        u = (await s.execute(select(User).where(User.id == 8001))).scalar_one()
        assert "fajr" in (u.settings_json.get("prayer_tracker") or {}).get("done", [])


async def test_quick_counter_increment_and_reset(dp, bot, session_factory):
    from aiogram.methods import AnswerCallbackQuery, EditMessageText
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "x:counter:istighfar"))
    await dp.feed_update(bot, _callback_update(8001, "x:cnt:inc:istighfar"))
    await dp.feed_update(bot, _callback_update(8001, "x:cnt:inc:istighfar"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert "<b>2</b>" in edits[-1].text
    await dp.feed_update(bot, _callback_update(8001, "x:cnt:reset:istighfar"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert "<b>0</b>" in edits[-1].text


async def test_fasting_and_40_day_challenge(dp, bot, session_factory):
    from aiogram.methods import EditMessageText
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "x:fasting:toggle"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert "أيام هذا الشهر: <b>1</b>" in edits[-1].text
    await dp.feed_update(bot, _callback_update(8001, "x:dhikr40:done"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert "السلسلة الحالية: <b>1 يوم</b>" in edits[-1].text


async def test_quiz_flow_and_points(dp, bot, session_factory):
    from aiogram.methods import EditMessageText
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "x:quiz"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert "سؤال 1/5" in edits[-1].text
    for i in range(5):
        await dp.feed_update(bot, _callback_update(8001, f"x:quiz:a:{i}:0"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert "انتهت المسابقة" in edits[-1].text
    async with session_factory() as s:
        u = (await s.execute(select(User).where(User.id == 8001))).scalar_one()
        # أفضل نتيجة تبقى في الإعدادات، والنقاط تدخل دفتر النقاط الحقيقي
        assert "quiz_best" in u.settings_json
        entries = (
            await s.execute(
                select(PointsEntry).where(
                    PointsEntry.user_id == 8001, PointsEntry.reason == "quiz"
                )
            )
        ).scalars().all()
        assert sum(e.delta for e in entries) >= 0


async def test_quiz_points_go_to_ledger_with_daily_cap(session, user):
    from bot.handlers import extras

    assert await extras._award_quiz_points(session, user, 0) == 0
    awarded = [await extras._award_quiz_points(session, user, 3) for _ in range(4)]
    await session.commit()
    assert awarded[:3] == [3, 3, 3]
    assert awarded[3] == 0  # الحد اليومي 3 مسابقات مكافأة
    from bot.services import points_service
    assert await points_service.balance(session, user.id) == 9


async def test_zakat_calculator(dp, bot):
    from aiogram.methods import SendMessage
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "x:zakat"))
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(8001, "10000", update_id=31))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "250.00" in sends[-1].text


async def test_add_and_list_dua(dp, bot, session_factory):
    from aiogram.methods import EditMessageText, SendMessage
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "x:add:duas"))
    bot.session.calls.clear()
    await dp.feed_update(bot, _message_update(8001, "اللهم اغفر لي ولوالدي", update_id=32))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "تم حفظه" in sends[-1].text
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "x:list:duas"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "اللهم اغفر لي ولوالدي" in edits[-1].text


async def test_stats_page_aggregates_stats(dp, bot, session_factory):
    from aiogram.methods import EditMessageText
    await _seed(session_factory)
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "x:stats"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "إحصائياتي الإيمانية" in edits[-1].text
    assert "صلوات اليوم" in edits[-1].text


async def test_haram_videos_seeded_and_listed(dp, bot, session_factory, monkeypatch):
    from aiogram.methods import SendPhoto
    from bot.services import haram_thumb_service

    async def no_download(url):
        return None

    monkeypatch.setattr(haram_thumb_service, "fetch_image_bytes", no_download)
    await _seed(session_factory)
    async with session_factory() as s:
        count = len(
            (await s.execute(select(HaramMedia.id).where(HaramMedia.kind == "video"))).all()
        )
        assert count == len(HARAM_VIDEOS) >= 400
        first = (
            await s.execute(
                select(HaramMedia).where(HaramMedia.kind == "video").order_by(HaramMedia.sort_order).limit(1)
            )
        ).scalar_one()
        assert first.url.startswith("https://t.me/moathemam/")
        assert first.thumbnail_url and first.thumbnail_url.startswith("http")
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "hr:kind:video:0"))
    photos = [c for c in bot.session.calls if isinstance(c, SendPhoto)]
    assert photos and "فيديوهات" in photos[-1].caption
    cbs = [
        b.callback_data
        for row in photos[-1].reply_markup.inline_keyboard
        for b in row
        if b.callback_data
    ]
    assert any(c.startswith("hr:item:") for c in cbs)
    assert sum(1 for c in cbs if c.startswith("hr:item:")) == 6


async def test_new_reciters_and_utmani_grid(dp, bot, session_factory, monkeypatch):
    from aiogram.methods import EditMessageText, SendPhoto
    from bot.content.seed_utmani import UTMANI_VIDEOS
    from bot.services import haram_thumb_service
    from bot.database.models import Reciter

    async def no_download(url):
        return None

    monkeypatch.setattr(haram_thumb_service, "fetch_image_bytes", no_download)
    await _seed(session_factory)
    async with session_factory() as s:
        slugs = {r.slug for r in (await s.execute(select(Reciter))).scalars().all()}
        assert {"ahmad_naina", "mustafa_ismail", "mustafa_ismail_mujawwad", "banna", "banna_mujawwad"} <= slugs
        assert {
            "husary", "husary_mujawwad", "husary_warsh",
            "husary_duri", "husary_qalun", "husary_muallim",
        } <= slugs
        for slug in ("husary", "husary_mujawwad", "husary_warsh", "husary_duri", "husary_qalun", "husary_muallim"):
            h = (await s.execute(select(Reciter).where(Reciter.slug == slug))).scalar_one()
            assert "mahmoud-husary" in h.edition and h.source == "mp3quran"
        naina = (await s.execute(select(Reciter).where(Reciter.slug == "ahmad_naina"))).scalar_one()
        assert "ahmad-naina" in naina.edition and naina.source == "mp3quran"

    for cb, needle in (
        ("q:ismail", "مصطفى إسماعيل"),
        ("q:naina", "أحمد نعينع"),
        ("q:husary", "الحصري"),
        ("q:banna", "محمود علي البنا"),
    ):
        bot.session.calls.clear()
        await dp.feed_update(bot, _callback_update(8001, cb))
        edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
        assert edits and needle in edits[-1].text

    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "q:utmani:0"))
    photos = [c for c in bot.session.calls if isinstance(c, SendPhoto)]
    assert photos and "العتموني" in photos[-1].caption
    assert len(UTMANI_VIDEOS) >= 100
    url_buttons = [
        b for row in photos[-1].reply_markup.inline_keyboard for b in row if b.url
    ]
    assert len(url_buttons) == 6 and all("youtube.com/watch" in b.url for b in url_buttons)
