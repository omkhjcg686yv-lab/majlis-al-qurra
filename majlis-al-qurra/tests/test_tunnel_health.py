"""التحقق من وصول الرابط العام قبل إعلانه: لا يُعلَن نفق ميت."""
from __future__ import annotations

from bot.web import tunnel


class FakeResponse:
    def __init__(self, status, body=None, boom=False):
        self.status_code = status
        self._body = body
        self._boom = boom

    def json(self):
        if self._boom:
            raise ValueError("not json")
        return self._body


class FakeClient:
    def __init__(self, responses, sink):
        self._responses = responses
        self._sink = sink

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url):
        self._sink.append(url)
        item = self._responses.pop(0) if self._responses else FakeResponse(200, {"ok": True})
        if isinstance(item, Exception):
            raise item
        return item


def _patch(monkeypatch, responses, sink):
    shared = list(responses)
    monkeypatch.setattr(
        tunnel,
        "httpx",
        type("M", (), {"AsyncClient": lambda **k: FakeClient(shared, sink)}),
    )


async def test_is_reachable_true_when_health_ok(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResponse(200, {"ok": True})], seen)
    assert await tunnel.is_reachable("https://abc.trycloudflare.com") is True
    assert seen == ["https://abc.trycloudflare.com/health"]


async def test_is_reachable_strips_endpoint_path(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResponse(200, {"ok": True})], seen)
    assert await tunnel.is_reachable("https://abc.trycloudflare.com/api/exam-result/") is True
    assert seen == ["https://abc.trycloudflare.com/health"]


async def test_is_reachable_false_on_bad_status(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResponse(530, None)], seen)
    assert await tunnel.is_reachable("https://abc.trycloudflare.com") is False


async def test_is_reachable_false_when_body_not_ok(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResponse(200, {"ok": False})], seen)
    assert await tunnel.is_reachable("https://abc.trycloudflare.com") is False


async def test_is_reachable_false_on_dns_error(monkeypatch):
    seen = []
    _patch(monkeypatch, [RuntimeError("dns")], seen)
    assert await tunnel.is_reachable("https://abc.trycloudflare.com") is False


async def test_is_reachable_false_without_url():
    assert await tunnel.is_reachable("") is False


async def test_wait_reachable_returns_true_when_it_recovers(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResponse(530, None), RuntimeError("dns"), FakeResponse(200, {"ok": True})], seen)
    assert await tunnel.wait_reachable("https://abc.trycloudflare.com", timeout=5, interval=0) is True
    assert len(seen) == 3


async def test_wait_reachable_gives_up_after_timeout(monkeypatch):
    seen = []
    _patch(monkeypatch, [FakeResponse(530, None) for _ in range(20)], seen)
    assert await tunnel.wait_reachable("https://abc.trycloudflare.com", timeout=0, interval=0) is False
    assert len(seen) == 1
