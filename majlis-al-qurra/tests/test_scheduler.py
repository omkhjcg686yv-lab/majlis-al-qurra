from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from bot.database.models import Broadcast, User
from bot.scheduler.broadcasts import process_broadcast
from bot.scheduler.notifications import check_user


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text))


async def test_morning_notification_sent_once_per_day(session, user):
    bot = FakeBot()
    local_date = date(2026, 12, 22)
    now_utc = datetime(2026, 12, 22, 4, 30, tzinfo=timezone.utc)  # 07:30 Riyadh
    await check_user(bot, session, user, now_utc)
    assert any("أذكار الصباح" in text for _, text in bot.sent)
    assert user.last_sent_morning == local_date
    assert user.last_sent_evening is None
    count_first = len(bot.sent)
    await check_user(bot, session, user, now_utc)
    assert len(bot.sent) == count_first


async def test_wird_reminder_reports_progress(session, user):
    from bot.database.models import DailyWird
    bot = FakeBot()
    local_date = date(2026, 12, 22)
    session.add(DailyWird(user_id=user.id, day=local_date, pages_target=4, pages_done=1))
    user.wird_pages_target = 4
    user.last_sent_morning = local_date
    user.last_sent_evening = local_date
    await session.commit()
    now_utc = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)  # 18:00 Riyadh (past 17:00 wird)
    await check_user(bot, session, user, now_utc)
    wird_msgs = [t for _, t in bot.sent if "الورد اليومي" in t]
    assert wird_msgs
    assert "1 من 4" in wird_msgs[0]
    assert user.last_sent_wird == local_date


async def test_disabled_notifications_not_sent(session, user):
    bot = FakeBot()
    user.notifications_enabled = False
    await session.commit()
    await check_user(bot, session, user, datetime(2026, 12, 22, 4, 30, tzinfo=timezone.utc))
    assert bot.sent == []


async def test_broadcast_delivery_excludes_banned(session, session_factory):
    session.add_all([
        User(id=2001, first_name="A", is_banned=False),
        User(id=2002, first_name="B", is_banned=True),
    ])
    bc = Broadcast(admin_id=7001, text="إعلان تجريبي", audience="all", status="pending")
    session.add(bc)
    await session.commit()
    bot = FakeBot()
    await process_broadcast(bot, session_factory, bc.id)
    assert [cid for cid, _ in bot.sent] == [2001]
    async with session_factory() as s:
        refreshed = await s.get(Broadcast, bc.id)
        assert refreshed.status == "done"
        assert refreshed.total == 1
        assert refreshed.sent == 1
        assert refreshed.failed == 0


async def test_periodic_messages_4h_and_quiet_hours(session, user, monkeypatch):
    from bot.scheduler import inspirations
    from bot.services import quran_service

    async def fake_ayah(surah_no, ayah_no):
        return {"key": f"{surah_no}:{ayah_no}", "text": "نص آية تجريبي"}

    monkeypatch.setattr(quran_service, "get_ayah", fake_ayah)
    bot = FakeBot()
    user.timezone = "Asia/Riyadh"
    await session.commit()

    # هدوء ليلي: 7:30 ص و10:30 م بتوقيت الرياض — لا إرسال
    await inspirations.check_user(
        bot, session, user, datetime(2026, 12, 22, 4, 30, tzinfo=timezone.utc)
    )
    await inspirations.check_user(
        bot, session, user, datetime(2026, 12, 22, 19, 30, tzinfo=timezone.utc)
    )
    assert bot.sent == []

    # فترة 8 ص: يُرسل مرة واحدة فقط
    await inspirations.check_user(
        bot, session, user, datetime(2026, 12, 22, 5, 0, tzinfo=timezone.utc)
    )
    assert len(bot.sent) == 1
    assert user.settings_json.get("periodic_last_slot") == "2026-12-22:08"
    await inspirations.check_user(
        bot, session, user, datetime(2026, 12, 22, 5, 30, tzinfo=timezone.utc)
    )
    assert len(bot.sent) == 1

    # فترة 12 ظ: رسالة جديدة
    await inspirations.check_user(
        bot, session, user, datetime(2026, 12, 22, 9, 5, tzinfo=timezone.utc)
    )
    assert len(bot.sent) == 2
    assert user.settings_json.get("periodic_last_slot") == "2026-12-22:12"

    # 8 م آخر فترة مسموحة
    await inspirations.check_user(
        bot, session, user, datetime(2026, 12, 22, 17, 0, tzinfo=timezone.utc)
    )
    assert len(bot.sent) == 3
    assert user.settings_json.get("periodic_last_slot") == "2026-12-22:20"

    # 10 م فأكثر: لا إرسال
    await inspirations.check_user(
        bot, session, user, datetime(2026, 12, 22, 19, 0, tzinfo=timezone.utc)
    )
    assert len(bot.sent) == 3


async def test_periodic_messages_respect_switches(session, user):
    from bot.scheduler import inspirations

    bot = FakeBot()
    user.notifications_enabled = False
    await session.commit()
    await inspirations.check_user(
        bot, session, user, datetime(2026, 12, 22, 5, 0, tzinfo=timezone.utc)
    )
    assert bot.sent == []

    user.notifications_enabled = True
    user.settings_json = {"periodic_messages": False}
    await session.commit()
    await inspirations.check_user(
        bot, session, user, datetime(2026, 12, 22, 5, 0, tzinfo=timezone.utc)
    )
    assert bot.sent == []


async def test_periodic_kind_rotation_and_fallback(session, user, monkeypatch):
    from bot.scheduler import inspirations
    from bot.services import quran_service
    from bot.services.http import HttpError

    async def failing_ayah(surah_no, ayah_no):
        raise HttpError("network down")

    monkeypatch.setattr(quran_service, "get_ayah", failing_ayah)
    msg = await inspirations.build_message(session, "ayah")
    assert msg is not None and "دعاء" in msg[0]
    assert inspirations.kind_for_slot(
        datetime(2026, 12, 22, 8, 0, tzinfo=ZoneInfo("Asia/Riyadh")), 8
    ) in inspirations.KINDS
    assert inspirations.current_slot(datetime(2026, 12, 22, 7, 59)) is None
    assert inspirations.current_slot(datetime(2026, 12, 22, 22, 0)) is None
    assert inspirations.current_slot(datetime(2026, 12, 22, 21, 59)) == ("2026-12-22:20", 20)
