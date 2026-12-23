"""سطر الرعاية: مكانه، حدود تكراره، أرقامه، وأماكن لا يظهر فيها أبدًا."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from bot.database.models import Ad, AdEvent, AppSetting
from bot.services import ads_service


async def _enable(session, enabled: bool = True):
    session.add(AppSetting(key="ads_enabled", value={"enabled": enabled}))
    await session.commit()


async def _ad(session, text="مكتبة النور — مصاحف وهدايا", url="https://example.test/noor"):
    ad = Ad(text=text, url=url, is_active=True)
    session.add(ad)
    await session.commit()
    return ad


async def test_no_ad_when_switch_is_off(session):
    await _enable(session, False)
    await _ad(session)
    assert await ads_service.pick_ad(session, 5001) is None


async def test_no_ad_before_the_owner_adds_one(session):
    await _enable(session)
    assert await ads_service.pick_ad(session, 5001) is None


async def test_active_ad_is_shown_once_then_held_back(session):
    await _enable(session)
    ad = await _ad(session)
    picked = await ads_service.pick_ad(session, 5001)
    assert picked is not None and picked.id == ad.id
    await ads_service.record_impression(session, picked, 5001)
    await session.commit()
    # نفس المستخدم لا يرى سطرًا آخر في نصف ساعة
    assert await ads_service.pick_ad(session, 5001) is None
    # ومستخدم آخر يرى الإعلان عاديًا
    assert (await ads_service.pick_ad(session, 5002)).id == ad.id


async def test_same_ad_not_repeated_within_twelve_hours(session):
    await _enable(session)
    first = await _ad(session, "الراعي الأول", "https://example.test/a")
    second = await _ad(session, "الراعي الثاني", "https://example.test/b")
    now = datetime.now(timezone.utc)
    session.add(AdEvent(ad_id=first.id, user_id=5003, kind="impression",
                        created_at=now - timedelta(minutes=45)))
    await session.commit()
    picked = await ads_service.pick_ad(session, 5003)
    assert picked is not None and picked.id == second.id
    session.add(AdEvent(ad_id=second.id, user_id=5003, kind="impression",
                        created_at=now - timedelta(minutes=44)))
    await session.commit()
    assert await ads_service.pick_ad(session, 5003) is None


async def test_paused_ad_is_skipped(session):
    await _enable(session)
    ad = await _ad(session)
    ad.is_active = False
    await session.commit()
    assert await ads_service.pick_ad(session, 5001) is None


async def test_impressions_and_clicks_are_counted(session):
    await _enable(session)
    ad = await _ad(session)
    await ads_service.record_impression(session, ad, 5004)
    await ads_service.record_impression(session, ad, 5005)
    await ads_service.record_click(session, ad, 5004)
    await session.commit()
    fresh = await session.get(Ad, ad.id)
    assert fresh.impressions == 2
    assert fresh.clicks == 1
    kinds = dict(
        (
            await session.execute(
                select(AdEvent.kind, func.count(AdEvent.id)).group_by(AdEvent.kind)
            )
        ).all()
    )
    assert kinds == {"impression": 2, "click": 1}


def test_ad_line_is_labelled_as_sponsorship():
    ad = Ad(text="مكتبة النور <b>عرض</b>", url="https://example.test/x")
    line = ads_service.ad_line(ad)
    assert "رعاية" in line
    assert "<b>" not in line  # النص يُهرَّب قبل عرضه في HTML
