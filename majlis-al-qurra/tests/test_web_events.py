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
