"""أحداث التطبيق: محتوى عام، CORS للنطاق وحده، وحدّ للطلبات."""
from __future__ import annotations

from aiohttp.test_utils import TestClient, TestServer

from bot.web import events

ORIGIN = {"Origin": events.PLATFORM_ORIGIN}
FOREIGN = {"Origin": "https://example.com"}


class FakeStore:
    def __init__(self, rows):
        self._rows = rows


async def _client(store=None):
    return TestClient(TestServer(events.build_events_app(store=store)))


async def test_events_returns_items_with_platform_cors(monkeypatch):
    async def fake_exams(limit=events.EXAMS_SHOWN):
        return [
            {
                "id": "exam-1",
                "title": "امتحان جديد: امتحان الرياضيات",
                "body": "الرياضيات · ٣٠ سؤال",
                "url": "https://example.org/math.html",
                "kind": "exam",
            }
        ]

    monkeypatch.setattr(events, "_exam_items", fake_exams)
    async with await _client() as client:
        resp = await client.get("/api/events", headers=ORIGIN)
        assert resp.status == 200
        body = await resp.json()
        assert body["ok"] is True
        assert body["items"][0]["id"] == "exam-1"
        assert resp.headers["Access-Control-Allow-Origin"] == events.PLATFORM_ORIGIN


async def test_foreign_origin_gets_no_cors(monkeypatch):
    async def fake_exams(limit=events.EXAMS_SHOWN):
        return []

    monkeypatch.setattr(events, "_exam_items", fake_exams)
    async with await _client() as client:
        resp = await client.get("/api/events", headers=FOREIGN)
        assert "Access-Control-Allow-Origin" not in resp.headers


async def test_preflight_ok(monkeypatch):
    async with await _client() as client:
        resp = await client.options("/api/events", headers=ORIGIN)
        assert resp.status == 204
        assert resp.headers["Access-Control-Allow-Origin"] == events.PLATFORM_ORIGIN


async def test_results_item_is_aggregate_only(monkeypatch):
    from datetime import datetime, timezone

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store = FakeStore([{"name": "طالب", "phone": "01000000000", "submitted_at": stamp}])

    async def fake_exams(limit=events.EXAMS_SHOWN):
        return []

    monkeypatch.setattr(events, "_exam_items", fake_exams)
    async with await _client(store=store) as client:
        body = await (await client.get("/api/events", headers=ORIGIN)).json()
        item = body["items"][0]
        assert item["id"] == "results-24h"
        assert "١" in item["body"] or "1" in item["body"]
        text = str(body)
        assert "01000000000" not in text and "طالب" not in text


async def test_events_survive_a_broken_source(monkeypatch):
    async def boom(limit=events.EXAMS_SHOWN):
        raise RuntimeError("db down")

    monkeypatch.setattr(events, "_exam_items", boom)
    async with await _client() as client:
        resp = await client.get("/api/events", headers=ORIGIN)
        assert resp.status == 200
        assert (await resp.json())["items"] == []


async def test_rate_limit_blocks_after_the_window_limit(monkeypatch):
    async def fake_exams(limit=events.EXAMS_SHOWN):
        return []

    monkeypatch.setattr(events, "_exam_items", fake_exams)
    limit, _window = events.IP_LIMIT
    async with await _client() as client:
        statuses = [(await client.get("/api/events", headers=ORIGIN)).status for _ in range(limit + 1)]
        assert statuses[:limit] == [200] * limit
        assert statuses[-1] == 429


async def test_events_route_mounted_on_the_web_app():
    from bot.web import exam_results

    app = exam_results.build_app(None, owner_id=7001, token="t")
    paths = {(r.method, r.resource.canonical) for r in app.router.routes()}
    assert ("GET", "/api/events") in paths


# ── الكود الجديد: since، الورد، الأذان، الهدوء، السقف ───────────────────────

from datetime import date, datetime, timedelta, timezone  # noqa: E402


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _quiet_off(monkeypatch):
    """يعطّل المولّدات الآلية عشان نختبر المحتوى وحده."""
    monkeypatch.setattr(events, "_wird_item", lambda now: None)
    monkeypatch.setattr(events, "_adhan_items", lambda now: [])


async def test_since_newer_than_everything_returns_nothing(monkeypatch):
    async def fake_exams(limit=events.EXAMS_SHOWN):
        return [
            {
                "id": "exam-1",
                "title": "امتحان",
                "body": "الرياضيات",
                "url": "#/competitions",
                "kind": "exam",
                "ts": "2027-01-01T10:00:00+00:00",
            }
        ]

    _quiet_off(monkeypatch)
    monkeypatch.setattr(events, "_exam_items", fake_exams)
    async with await _client() as client:
        resp = await client.get(
            "/api/events", params={"since": "2027-01-02T00:00:00+00:00"}, headers=ORIGIN
        )
        body = await resp.json()
        assert resp.status == 200
        assert body["items"] == []
        assert body["since"] == "2027-01-02T00:00:00+00:00"

        older = await client.get(
            "/api/events", params={"since": "2027-01-01T00:00:00+00:00"}, headers=ORIGIN
        )
        assert [item["id"] for item in (await older.json())["items"]] == ["exam-1"]


async def test_invalid_since_is_rejected(monkeypatch):
    _quiet_off(monkeypatch)

    async def fake_exams(limit=events.EXAMS_SHOWN):
        return []

    monkeypatch.setattr(events, "_exam_items", fake_exams)
    async with await _client() as client:
        bad = await client.get("/api/events", params={"since": "امبارح"}, headers=ORIGIN)
        assert bad.status == 400
        assert (await bad.json())["error"] == "invalid_since"

        empty = await client.get("/api/events", params={"since": ""}, headers=ORIGIN)
        assert empty.status == 200
        assert (await empty.json())["since"] is None


def test_wird_id_is_stable_per_day_and_fires_once():
    day = date(2027, 3, 9)
    fajr = events.prayer_times(day)["fajr"]
    fire = fajr + timedelta(minutes=30)

    first = events._wird_item(fire + timedelta(minutes=1))
    second = events._wird_item(fire + timedelta(hours=2))
    assert first is not None and second is not None
    assert first["id"] == second["id"] == "wird-2027-03-09"
    assert first["url"] == "#/quran"

    # قبل وقته أو بعد نافذته: مفيش إشعار
    assert events._wird_item(fire - timedelta(minutes=5)) is None
    assert events._wird_item(fire + timedelta(hours=events.WIRD_WINDOW_HOURS, minutes=1)) is None
    # يوم تالي: id مختلف
    nxt = events._wird_item(events.prayer_times(date(2027, 3, 10))["fajr"] + timedelta(minutes=31))
    assert nxt["id"] == "wird-2027-03-10"


def test_adhan_covers_five_prayers_ten_minutes_before():
    day = date(2027, 3, 9)
    times = events.prayer_times(day)
    assert set(times) == {"fajr", "dhuhr", "asr", "maghrib", "isha"}
    for key, when in times.items():
        fire = when - timedelta(minutes=events.ADHAN_LEAD_MIN)
        items = events._adhan_items(fire + timedelta(minutes=1))
        match = [item for item in items if item["id"] == f"adhan-{key}-2027-03-09"]
        assert match, key
        item = match[0]
        assert item["ts"] == _iso(fire)
        assert item["url"] == "#/worship"
        assert item["kind"] == "adhan"


def test_fajr_adhan_fires_inside_the_quiet_window():
    """الفجر مستثنى: في الصيف فجر القاهرة ~٤:١٠، فإشعاره (٤:٠٠) جوّه نافذة الهدوء."""
    day = date(2027, 6, 15)
    fajr = events.prayer_times(day)["fajr"]
    fire = fajr - timedelta(minutes=events.ADHAN_LEAD_MIN)
    assert events._in_quiet_hours(fire) is True          # جوّه النافذة
    items = events._adhan_items(fire + timedelta(minutes=1))
    assert any(item["id"] == "adhan-fajr-2027-06-15" for item in items)


async def test_content_at_2am_is_dropped(monkeypatch):
    async def fake_exams(limit=events.EXAMS_SHOWN):
        return [
            {
                "id": "exam-night",
                "title": "امتحان بالليل",
                "body": "الرياضيات",
                "url": "#/competitions",
                "kind": "exam",
                "ts": "2027-01-01T00:00:00+00:00",   # ٢ ص بتوقيت القاهرة
            }
        ]

    _quiet_off(monkeypatch)
    monkeypatch.setattr(events, "_exam_items", fake_exams)
    async with await _client() as client:
        body = await (await client.get("/api/events", headers=ORIGIN)).json()
        assert body["items"] == []


async def test_daily_cap_keeps_three_content_items(monkeypatch):
    async def fake_exams(limit=events.EXAMS_SHOWN):
        return [
            {
                "id": f"exam-{index}",
                "title": f"امتحان {index}",
                "body": "الرياضيات",
                "url": "#/competitions",
                "kind": "exam",
                "ts": f"2027-01-01T1{index}:00:00+00:00",   # ١٢–٤ عصرًا بالقاهرة
            }
            for index in range(5)
        ]

    _quiet_off(monkeypatch)
    monkeypatch.setattr(events, "_exam_items", fake_exams)
    async with await _client() as client:
        body = await (await client.get("/api/events", headers=ORIGIN)).json()
        ids = [item["id"] for item in body["items"]]
        assert len(ids) == events.MAX_DAILY == 3
        assert ids == ["exam-4", "exam-3", "exam-2"]      # الأحدث الأول
