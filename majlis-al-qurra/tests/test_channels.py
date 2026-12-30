"""اختبارات نشر القناة: الجدول، الصلاحيات، منع التكرار، والتسجيل في القاعدة."""
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest

from bot.database.models import (
    ChannelFeed,
    ChannelPost,
    Dhikr,
    DhikrCategory,
    Hadith,
    MahfilRecording,
)
from bot.scheduler import channels as channel_scheduler
from bot.services import channel_service


class FakeBot:
    """بوت وهمي: يسجّل ما أُرسل، ويجيب على أسئلة الصلاحيات بلا شبكة."""

    def __init__(self, *, status="administrator", can_post=True, send_error=None):
        self.sent = []
        self.status = status
        self.can_post = can_post
        self.send_error = send_error
        self.me_calls = 0

    async def me(self):
        self.me_calls += 1
        return SimpleNamespace(id=999, username="MajlsAlQurraBot")

    async def get_chat(self, chat_id):
        return SimpleNamespace(
            id=int(str(chat_id).lstrip("-")) * -1 if str(chat_id).startswith("-") else chat_id,
            title="قناة الاختبار",
            username="test_channel",
            type="channel",
        )

    async def get_chat_member(self, chat_id, user_id):
        return SimpleNamespace(
            status=self.status,
            can_post_messages=self.can_post,
            can_restrict_members=True,
            can_delete_messages=True,
        )

    async def send_message(self, chat_id, text, **kwargs):
        if self.send_error:
            raise self.send_error
        self.sent.append(("message", chat_id, text))
        return SimpleNamespace(message_id=len(self.sent))

    async def send_audio(self, chat_id, file_id, **kwargs):
        self.sent.append(("audio", chat_id, kwargs.get("caption") or ""))
        return SimpleNamespace(message_id=len(self.sent))

    async def send_video(self, chat_id, file_id, **kwargs):
        self.sent.append(("video", chat_id, kwargs.get("caption") or ""))
        return SimpleNamespace(message_id=len(self.sent))

    async def send_voice(self, chat_id, file_id, **kwargs):
        self.sent.append(("voice", chat_id, kwargs.get("caption") or ""))
        return SimpleNamespace(message_id=len(self.sent))

    async def send_document(self, chat_id, file_id, **kwargs):
        self.sent.append(("document", chat_id, kwargs.get("caption") or ""))
        return SimpleNamespace(message_id=len(self.sent))


def test_parse_chat_ref_variants():
    assert channel_service.parse_chat_ref("@majlis") == "@majlis"
    assert channel_service.parse_chat_ref("majlis") == "@majlis"
    assert channel_service.parse_chat_ref("https://t.me/majlis") == "@majlis"
    assert channel_service.parse_chat_ref("-1001234567890") == -1001234567890
    assert channel_service.parse_chat_ref("") is None
    assert channel_service.parse_chat_ref("كلام عشوائي هنا") is None


def test_parse_hhmm_variants():
    assert channel_service.parse_hhmm("09:30") == time(9, 30)
    assert channel_service.parse_hhmm("9.05") == time(9, 5)
    assert channel_service.parse_hhmm("0930") == time(9, 30)
    assert channel_service.parse_hhmm("25:00") is None
    assert channel_service.parse_hhmm("بلا معنى") is None


def test_interval_due():
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    feed = ChannelFeed(chat_id=-1001, is_active=True, schedule_mode="interval", interval_hours=6)
    assert channel_service.is_due(feed, now) is True  # لم يُنشر بعد
    feed.last_published_at = now - timedelta(hours=5)
    assert channel_service.is_due(feed, now) is False
    feed.last_published_at = now - timedelta(hours=7)
    assert channel_service.is_due(feed, now) is True
    feed.is_active = False
    assert channel_service.is_due(feed, now) is False


def test_daily_due_uses_local_time():
    feed = ChannelFeed(
        chat_id=-1002, is_active=True, schedule_mode="daily",
        daily_time="09:00", timezone="Africa/Cairo",
    )
    # 06:30 UTC = 08:30 القاهرة: قبل الموعد
    assert channel_service.is_due(feed, datetime(2026, 12, 30, 6, 30, tzinfo=timezone.utc)) is False
    # 07:30 UTC = 09:30 القاهرة: بعد الموعد ولم يُنشر اليوم
    assert channel_service.is_due(feed, datetime(2026, 12, 30, 7, 30, tzinfo=timezone.utc)) is True
    feed.last_published_at = datetime(2026, 12, 30, 7, 35, tzinfo=timezone.utc)
    assert channel_service.is_due(feed, datetime(2026, 12, 30, 20, 0, tzinfo=timezone.utc)) is False
    # يوم جديد بعد الموعد
    assert channel_service.is_due(feed, datetime(2026, 12, 31, 8, 0, tzinfo=timezone.utc)) is True


def test_toggle_kind_keeps_one_type():
    feed = ChannelFeed(chat_id=-1003, content_types=["hadith"])
    assert channel_service.toggle_kind(feed, "hadith") is False
    assert feed.content_types == ["hadith"]
    assert channel_service.toggle_kind(feed, "adhkar") is True
    assert feed.content_types == ["hadith", "adhkar"]
    assert channel_service.toggle_kind(feed, "hadith") is True
    assert feed.content_types == ["adhkar"]


async def test_bot_rights_reports_missing_permission():
    bot = FakeBot(status="administrator", can_post=False)
    rights = await channel_service.bot_rights(bot, -1001, scope="channel")
    assert rights["ok"] is False
    assert any("نشر المنشورات" in item for item in rights["missing"])

    bot2 = FakeBot(status="member")
    rights2 = await channel_service.bot_rights(bot2, -1001, scope="channel")
    assert rights2["ok"] is False
    assert any("مش أدمن" in item for item in rights2["missing"])

    bot3 = FakeBot()
    assert (await channel_service.bot_rights(bot3, -1001, scope="channel"))["ok"] is True


async def test_build_hadith_post_escapes_and_formats(session):
    session.add(Hadith(book="صحيح البخاري", number="1", text="إنما الأعمال <بالنيات>",
                       narrator="عمر", source="البخاري", grade="صحيح"))
    await session.commit()
    feed = ChannelFeed(chat_id=-1004, content_types=["hadith"])
    session.add(feed)
    await session.commit()
    post = await channel_service.build_post(session, feed, "hadith")
    assert post is not None
    assert "&lt;بالنيات&gt;" in post["text"]
    assert "حديث اليوم" in post["text"]


async def test_build_adhkar_avoids_recent_repeats(session):
    category = DhikrCategory(key="morning", title="أذكار الصباح")
    session.add(category)
    await session.commit()
    for i in range(3):
        session.add(Dhikr(category_id=category.id, text=f"ذكر رقم {i}", source="مسلم"))
    feed = ChannelFeed(chat_id=-1005, content_types=["adhkar"])
    session.add(feed)
    await session.commit()
    first = await channel_service.build_post(session, feed, "adhkar")
    session.add(ChannelPost(feed_id=feed.id, kind="adhkar", ref=first["ref"]))
    await session.commit()
    second = await channel_service.build_post(session, feed, "adhkar")
    assert second is not None
    assert second["ref"] != first["ref"]


async def test_build_tafsir_uses_quran_service(session, monkeypatch):
    async def fake_ayah(surah, ayah):
        return {"key": f"{surah}:{ayah}", "text": "نص الآية"}

    async def fake_tafsir(surah, ayah):
        return "معنى الآية باختصار."

    monkeypatch.setattr(channel_service.quran_service, "get_ayah", fake_ayah)
    monkeypatch.setattr(channel_service.quran_service, "get_tafsir", fake_tafsir)
    feed = ChannelFeed(chat_id=-1006, content_types=["tafsir"])
    session.add(feed)
    await session.commit()
    post = await channel_service.build_post(session, feed, "tafsir")
    assert post is not None
    assert "نص الآية" in post["text"]
    assert "معنى الآية باختصار." in post["text"]


async def test_build_recitations_post_carries_file_id(session):
    session.add(MahfilRecording(file_unique_id="u1", file_id="FILE1", title="تلاوة الكهف",
                                media_kind="audio", needs_reimport=False))
    feed = ChannelFeed(chat_id=-1007, content_types=["recitations"])
    session.add(feed)
    await session.commit()
    post = await channel_service.build_post(session, feed, "recitations")
    assert post["media"]["file_id"] == "FILE1"
    assert post["media"]["kind"] == "audio"


async def test_publish_now_records_posts(session):
    session.add(Hadith(book="صحيح مسلم", number="2", text="الدين النصيحة", narrator="تميم",
                       source="مسلم", grade="صحيح"))
    feed = ChannelFeed(chat_id=-1008, is_active=True, content_types=["hadith"], posts_per_run=1)
    session.add(feed)
    await session.commit()
    bot = FakeBot()
    result = await channel_service.publish_now(bot, session, feed)
    assert result["ok"] is True
    assert len(bot.sent) == 1
    assert feed.last_published_at is not None
    stored = (await session.execute(ChannelPost.__table__.select())).all()
    assert len(stored) == 1


async def test_publish_now_refuses_without_admin(session):
    session.add(Hadith(book="صحيح مسلم", number="2", text="الدين النصيحة", narrator="تميم",
                       source="مسلم", grade="صحيح"))
    feed = ChannelFeed(chat_id=-1009, is_active=True, content_types=["hadith"])
    session.add(feed)
    await session.commit()
    bot = FakeBot(status="member")
    result = await channel_service.publish_now(bot, session, feed)
    assert result["ok"] is False
    assert bot.sent == []
    assert "أدمن" in (feed.last_error or "")
    assert feed.last_published_at is None


async def test_run_once_publishes_only_due_feeds(session_factory, session):
    session.add(Hadith(book="صحيح مسلم", number="3", text="من غش فليس منا", narrator="أبو هريرة",
                       source="مسلم", grade="صحيح"))
    due = ChannelFeed(chat_id=-1010, is_active=True, content_types=["hadith"], interval_hours=1)
    not_due = ChannelFeed(chat_id=-1011, is_active=True, content_types=["hadith"],
                          interval_hours=1,
                          last_published_at=datetime.now(timezone.utc) - timedelta(minutes=5))
    session.add_all([due, not_due])
    await session.commit()
    bot = FakeBot()
    now = datetime.now(timezone.utc)
    results = await channel_scheduler.run_once(bot, session_factory, now=now)
    assert len(results) == 1
    assert results[0][0].chat_id == -1010
    assert len(bot.sent) == 1


async def test_next_run_text_interval(session):
    feed = ChannelFeed(chat_id=-1012, is_active=True, schedule_mode="interval", interval_hours=3,
                       last_published_at=datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc),
                       timezone="Africa/Cairo")
    text = await channel_service.next_run_text(feed, datetime(2026, 12, 30, 10, 30, tzinfo=timezone.utc))
    assert text.startswith("2026-12-30 15:00")  # 13:00 UTC = 15:00 القاهرة


async def test_admin_list_and_feed_views_render(session):
    from bot.handlers.admin import channels as panel

    text, markup = await panel._list_view(session)
    assert "مفيش قنوات" in text
    assert markup.inline_keyboard

    feed = ChannelFeed(chat_id=-1013, title="قناة التجربة", is_active=True,
                       content_types=["hadith", "adhkar"], interval_hours=4,
                       posts_per_run=2, timezone="Africa/Cairo")
    session.add(feed)
    await session.commit()

    text, markup = await panel._list_view(session)
    assert "قناة التجربة" in text and "كل 4 ساعة" in text

    detail, detail_markup = await panel._feed_view(session, feed.id)
    assert "قناة التجربة" in detail
    assert "2" in detail
    flat = [btn.callback_data for row in detail_markup.inline_keyboard for btn in row]
    assert any(cb.startswith("adm:ch:publish:") for cb in flat)
    assert any(cb.startswith("adm:ch:kind:") for cb in flat)


async def test_ensure_feed_creates_once(session):
    feed = await channel_service.ensure_feed(session, -1014, title="قناة", owner_id=5)
    again = await channel_service.ensure_feed(session, -1014, title="قناة معدلة", owner_id=5)
    assert feed.id == again.id
    assert again.title == "قناة معدلة"
    feeds = await channel_service.list_feeds(session)
    assert len(feeds) == 1
