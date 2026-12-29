"""شهادة الإنجاز: توليد الصورة وشرط الاستحقاق."""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone

from aiogram.methods import EditMessageText, SendPhoto

from bot.database.models import DailyWird
from bot.services.card_service import render_certificate
from tests.test_flows import (  # noqa: F401
    _callback_update,
    bot,
    dp,
    shared_dp,
)


def test_certificate_png_is_rendered():
    path = render_certificate(
        "شهادة إنجاز", "أحمد عبد الله", ["🔥 سلسلة ورد: 7 يوم", "💰 رصيد النقاط: 12 نقطة"], "مجلس القراء"
    )
    try:
        assert os.path.exists(path)
        assert os.path.getsize(path) > 5000
        with open(path, "rb") as fh:
            assert fh.read(8) == b"\x89PNG\r\n\x1a\n"
    finally:
        os.remove(path)


async def test_certificate_locked_before_first_milestone(dp, bot):
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "x:cert"))
    edits = [c for c in bot.session.calls if isinstance(c, EditMessageText)]
    assert edits and "شهادة الإنجاز" in edits[-1].text
    assert "تُفتح بعد" in edits[-1].text


async def test_certificate_sent_after_milestone(dp, bot, session_factory):
    today = datetime.now(timezone.utc).date()
    async with session_factory() as s:
        s.add(DailyWird(user_id=8001, day=today, pages_target=1, pages_done=1))
        s.add(DailyWird(user_id=8001, day=today - timedelta(days=1), pages_target=1, pages_done=1))
        s.add(DailyWird(user_id=8001, day=today - timedelta(days=2), pages_target=1, pages_done=1))
        await s.commit()
    bot.session.calls.clear()
    await dp.feed_update(bot, _callback_update(8001, "x:cert"))
    photos = [c for c in bot.session.calls if isinstance(c, SendPhoto)]
    assert photos, "لم تُرسل صورة الشهادة"
