"""قسم «معاذ عليان»: المراجع، التصنيف بالسلسلة والنوع، والتشغيل بالفيديو."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from aiogram.methods import EditMessageText, SendMessage, SendVideo
from aiogram.types import Chat, Message, MessageOriginChannel, Update, User as TgUser
from aiogram.types import Video
from sqlalchemy import select

from bot.database.models import MahfilRecording
from bot.handlers import mahafil as mahafil_handler
from bot.services import mahafil_service
from tests.test_flows import (  # noqa: F401
    _callback_update,
    bot,
    dp,
    shared_dp,
)


def test_series_extraction():
    assert mahafil_service.series_from_title("خطبة الجمعة - فضل الصدقة") == "خطبة الجمعة"
    assert mahafil_service.series_from_title("شرح كتاب التوحيد (3)") == "شرح كتاب التوحيد"
    assert mahafil_service.series_from_title("مقطع") is None
    assert mahafil_service.series_from_hashtags(["#سلسلة_أسماء_الله", "#معاذ"]) == "أسماء الله"


def test_collection_detection_from_source():
    assert mahafil_service.collection_for_chat("moazvideos", "فيديوهات معاذ عليان") == "muadh"
    assert mahafil_service.collection_for_chat("@reelsmoaz", "أعوان معاذ عليان") == "muadh"
    assert mahafil_service.collection_for_chat("other_channel", "قناة أخرى") is None


def _forwarded_video_update(user_id: int, caption: str | None, *, username: str = "moazvideos") -> Update:
    return Update(
        update_id=91,
        message=Message(
            message_id=50,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=TgUser(id=user_id, is_bot=False, first_name="المالك"),
            caption=caption,
            video=Video(
                file_id="VIDEO-FILE-ID",
                file_unique_id="VIDEO-UNIQUE",
                width=640,
                height=360,
                duration=740,
                file_size=90_000_000,
            ),
            forward_origin=MessageOriginChannel(
                date=datetime.now(timezone.utc),
                chat=Chat(
                    id=-1001234567890,
                    type="channel",
                    title="فيديوهات معاذ عليان",
                    username=username,
                ),
                message_id=7,
            ),
        ),
    )


async def test_forwarded_video_lands_in_muadh_collection(dp, bot, session_factory):
    await dp.feed_update(bot, _forwarded_video_update(7001, "خطبة الجمعة - فضل الصدقة"))
    async with session_factory() as s:
        rows = (await s.execute(select(MahfilRecording))).scalars().all()
    assert len(rows) == 1
    row = rows[0]
    assert row.collection == "muadh"
    assert row.media_kind == "video"
    # لا سلسلة تُستنتج من العنوان: تحتاج هاشتاقًا صريحًا
    assert row.series == mahafil_service.MUADH_DEFAULT_SERIES
    assert row.source_channel == "moazvideos"
    assert row.file_id == "VIDEO-FILE-ID"


async def test_empty_caption_gets_a_neutral_title(dp, bot, session_factory):
    """بلا كابشن: عنوان محايد — لا اسم قارئ ولا وصف تلاوة من مسار المحافل."""
    await dp.feed_update(bot, _forwarded_video_update(7001, None, username="reelsmoaz"))
    async with session_factory() as s:
        row = (await s.execute(select(MahfilRecording))).scalars().one()
    assert row.collection == "muadh"
    assert row.title.strip()
    assert row.series
    # منع الرجوع للباگ: لا عنوان قارئ ولا وصف تلاوة
    assert mahafil_service.RECITER_TITLE not in row.title
    assert "تلاوة" not in row.title
    assert row.title == f"{mahafil_service.MUADH_TITLE} — 1"
    assert row.surah_number is None
    assert row.section == "unsorted"


async def test_caption_title_is_used_without_hashtags(dp, bot, session_factory):
    await dp.feed_update(
        bot, _forwarded_video_update(7001, "شرح كتاب التوحيد (2)\n#معاذ", username="moazvideos")
    )
    async with session_factory() as s:
        row = (await s.execute(select(MahfilRecording))).scalars().one()
    assert row.collection == "muadh"
    assert row.title == "شرح كتاب التوحيد (2)"
    assert "#" not in row.title
    # السلسلة لا تُستنتج من العنوان: تحتاج هاشتاقًا صريحًا
    assert row.series == mahafil_service.MUADH_DEFAULT_SERIES


async def test_series_comes_only_from_an_explicit_hashtag(dp, bot, session_factory):
    await dp.feed_update(
        bot,
        _forwarded_video_update(7001, "مسيحي (1)\n#سلسلة_حوارات_الأديان", username="moazvideos"),
    )
    async with session_factory() as s:
        row = (await s.execute(select(MahfilRecording))).scalars().one()
    assert row.title == "مسيحي (1)"
    assert row.series == "حوارات الأديان"


async def test_default_series_bucket_is_hidden_from_series_list(session):
    await mahafil_service.import_recording(
        session, file_id="X1", file_unique_id="U-X1", title="مقطع بلا سلسلة",
        media_kind="video", collection="muadh", series=mahafil_service.MUADH_DEFAULT_SERIES,
    )
    await mahafil_service.import_recording(
        session, file_id="X2", file_unique_id="U-X2", title="حلقة 1",
        media_kind="video", collection="muadh", series="حوارات الأديان",
    )
    await session.commit()
    names = [name for name, _count in await mahafil_service.muadh_series_counts(session)]
    assert names == ["حوارات الأديان"]


def test_muadh_title_never_uses_the_mahafil_parser():
    assert mahafil_service.muadh_title(None, index=12) == f"{mahafil_service.MUADH_TITLE} — 12"
    assert mahafil_service.muadh_title("  #معاذ  ", index=4) == f"{mahafil_service.MUADH_TITLE} — 4"


def test_unreadable_captions_fall_back_to_neutral_title():
    """أسماء ملفات ومجزوءات وأرقام ليست عناوين: تُستبدل بعنوان محايد."""
    for raw in (
        "AQNvOY2VVPZNIZsFFO1GYYL XWM9ymq No1OF4efTIFpv",
        "AQOtPbT 7ig9FJOrOQUPBA3gizNw",
        "12389421049318309",
        "IMG_20261227_183004",
    ):
        assert mahafil_service.looks_unreadable_title(raw) is True
        assert mahafil_service.muadh_title(raw, index=7) == f"{mahafil_service.MUADH_TITLE} — 7"
    # العناوين العربية المقروءة تبقى كما هي
    assert mahafil_service.muadh_title("شرح كتاب التوحيد (2)", index=7) == "شرح كتاب التوحيد (2)"


def _forwarded_photo_update(user_id: int) -> Update:
    from aiogram.types import PhotoSize

    return Update(
        update_id=95,
        message=Message(
            message_id=60,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=TgUser(id=user_id, is_bot=False, first_name="المالك"),
            photo=[PhotoSize(file_id="P1", file_unique_id="PU1", width=800, height=600)],
            forward_origin=MessageOriginChannel(
                date=datetime.now(timezone.utc),
                chat=Chat(id=-1001, type="channel", title="فيديوهات معاذ عليان", username="moazvideos"),
                message_id=9,
            ),
        ),
    )


def _forwarded_text_update(user_id: int, text: str) -> Update:
    return Update(
        update_id=96,
        message=Message(
            message_id=61,
            date=datetime.now(timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=TgUser(id=user_id, is_bot=False, first_name="المالك"),
            text=text,
            forward_origin=MessageOriginChannel(
                date=datetime.now(timezone.utc),
                chat=Chat(id=-1001, type="channel", title="فيديوهات معاذ عليان", username="moazvideos"),
                message_id=10,
            ),
        ),
    )


async def test_skipped_items_are_counted_in_the_summary(dp, bot):
    from bot.handlers import mahafil as mahafil_module
    from aiogram.methods import SendMessage

    await dp.feed_update(bot, _forwarded_photo_update(7001))
    await dp.feed_update(bot, _forwarded_text_update(7001, "منشور نصي بلا فيديو"))
    bot.session.calls.clear()
    await mahafil_module.flush_batch(7001)
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends, "لم يُرسل ملخص الاستيراد"
    text = sends[-1].text
    assert "تُخطّي" in text
    assert "صور" in text
    assert "نصوص" in text


async def test_mahafil_import_keeps_its_own_collection(session, user):
    await mahafil_service.import_recording(
        session,
        file_id="A1",
        file_unique_id="U1",
        title="محفل المنشاوي",
        media_kind="audio",
    )
    await session.commit()
    row = (await session.execute(select(MahfilRecording))).scalars().one()
    assert row.collection == "mahafil"
    assert await mahafil_service.count_recordings(session, collection="mahafil") == 1
    assert await mahafil_service.muadh_total(session) == 0


async def _seed_muadh(session) -> None:
    await mahafil_service.import_recording(
        session, file_id="V1", file_unique_id="U-V1", title="خطبة الجمعة - الصدقة",
        media_kind="video", collection="muadh", series="خطبة الجمعة", source_channel="moazvideos",
        duration=600,
    )
    await mahafil_service.import_recording(
        session, file_id="V2", file_unique_id="U-V2", title="خطبة الجمعة - الصبر",
        media_kind="video", collection="muadh", series="خطبة الجمعة", source_channel="moazvideos",
        duration=900,
    )
    await mahafil_service.import_recording(
        session, file_id="A1", file_unique_id="U-A1", title="درس أسماء الله - 1",
        media_kind="audio", collection="muadh", series="درس أسماء الله",
        source_channel="reelsmoaz", duration=300,
    )
    await session.commit()


async def test_counts_and_listing_by_kind_and_series(session):
    await _seed_muadh(session)
    assert await mahafil_service.muadh_total(session) == 3
    kinds = dict(await mahafil_service.muadh_kind_counts(session))
    assert kinds == {"video": 2, "audio": 1}
    series = dict(await mahafil_service.muadh_series_counts(session))
    assert series["خطبة الجمعة"] == 2
    videos = await mahafil_service.muadh_list(session, kind="video")
    assert len(videos) == 2
    one_series = await mahafil_service.muadh_list(session, series="درس أسماء الله")
    assert len(one_series) == 1


async def test_search_ignores_diacritics(session):
    await _seed_muadh(session)
    hits = await mahafil_service.muadh_search(session, "الصدقة")
    assert len(hits) == 1
    assert "الصدقة" in hits[0].title


async def test_hub_opens_with_entry_points(dp, bot, session_factory):
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "m:muadh"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "معاذ عليان" in edits[-1].text
    labels = [b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row]
    for expected in ("md:new:0", "md:kinds", "md:series", "md:search"):
        assert expected in labels


async def test_play_sends_video_not_audio(dp, bot, session_factory):
    async with session_factory() as s:
        await _seed_muadh(s)
        row = (
            await s.execute(select(MahfilRecording).where(MahfilRecording.media_kind == "video"))
        ).scalars().first()
        rid = row.id
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"md:play:{rid}"))
    assert any(isinstance(c, SendVideo) for c in bot.session.calls)
    async with session_factory() as s:
        u = (await s.execute(select(MahfilRecording.id))).scalars().all()
        assert rid in u


async def test_resume_replays_last_item(dp, bot, session_factory):
    async with session_factory() as s:
        await _seed_muadh(s)
        row = (await s.execute(select(MahfilRecording).order_by(MahfilRecording.id))).scalars().first()
        rid = row.id
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, f"md:play:{rid}"))
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "md:resume"))
    assert any(isinstance(c, SendVideo) for c in bot.session.calls)


async def test_search_flow_returns_buttons(dp, bot, session_factory):
    async with session_factory() as s:
        await _seed_muadh(s)
    await dp.feed_update(bot, _callback_update(8001, "md:search"))
    bot.session.calls.clear()
    from tests.test_flows import _message_update

    await dp.feed_update(bot, _message_update(8001, "الصبر"))
    sends = [c for c in bot.session.calls if isinstance(c, SendMessage)]
    assert sends and "نتائج البحث" in sends[-1].text
    labels = [b.callback_data for row in sends[-1].reply_markup.inline_keyboard for b in row]
    assert any(str(x).startswith("md:play:") for x in labels if x)


async def test_export_writes_seed_file(session, tmp_path, monkeypatch):
    await _seed_muadh(session)
    payload = await mahafil_service.muadh_payload(session)
    assert payload["collection"] == "muadh"
    assert len(payload["items"]) == 3
    assert all(item["collection"] == "muadh" for item in payload["items"])
    assert {item["series"] for item in payload["items"]} == {"خطبة الجمعة", "درس أسماء الله"}


async def test_seed_round_trip_restores_rows(session, tmp_path):
    await _seed_muadh(session)
    payload = await mahafil_service.muadh_payload(session)
    path = tmp_path / "muadh_seed.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    items = mahafil_service.load_seed(path)
    assert len(items) == 3
    assert items[0]["collection"] == "muadh"


async def test_committed_seed_merges_at_boot_and_is_idempotent(session):
    """بذرة معاذ الملتزمة في المستودع: تُدمج كاملة عند الإقلاع، والإقلاع التالي يتخطاها."""
    items = mahafil_service.load_seed(mahafil_service.MUADH_SEED_PATH)
    assert items, "بذرة قسم معاذ غير موجودة في المستودع"

    first = await mahafil_service.sync_muadh_seed(session)
    await session.commit()
    assert first["skipped"] is False
    assert await mahafil_service.muadh_total(session) == len(items)

    rows = (
        await session.execute(select(MahfilRecording).where(MahfilRecording.collection == "muadh"))
    ).scalars().all()
    assert all(row.file_id for row in rows)
    assert all((row.title or "").strip() for row in rows)

    second = await mahafil_service.sync_muadh_seed(session)
    assert second["skipped"] is True
    assert second["total"] == len(items)
