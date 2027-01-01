"""إعلان الرابط العام على المرحّل: الشكل، والنجاح، وأن الفشل لا يرمي استثناء."""
from __future__ import annotations

import json
from pathlib import Path

from bot.web import relay
from bot.web.store import get_token

ROOT = Path(__file__).resolve().parents[1]


class FakeResponse:
    def __init__(self, status):
        self.status_code = status


class FakeClient:
    def __init__(self, statuses, sink):
        self._statuses = list(statuses)
        self._sink = sink

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, content=None, headers=None):
        self._sink.append((url, json.loads(content.decode("utf-8")), headers))
        return FakeResponse(self._statuses.pop(0) if self._statuses else 200)


async def test_announce_posts_only_url_time_and_via(monkeypatch):
    sent = []
    monkeypatch.setattr(relay, "httpx", type("M", (), {"AsyncClient": lambda **k: FakeClient([200], sent)}))
    monkeypatch.setattr(relay, "ATTEMPTS", 1)
    ok = await relay.announce("https://abc.trycloudflare.com", "cloudflared")
    assert ok is True
    url, body, headers = sent[0]
    assert url == relay.RELAY_URL
    assert set(body) == {"url", "at", "via"}
    assert body["url"] == "https://abc.trycloudflare.com"
    assert body["via"] == "cloudflared"
    assert "secret" not in json.dumps(body).lower()
    assert headers["Content-Type"].startswith("text/plain")


async def test_announce_retries_then_gives_up_quietly(monkeypatch):
    sent = []
    monkeypatch.setattr(relay, "httpx", type("M", (), {"AsyncClient": lambda **k: FakeClient([500, 502, 503], sent)}))
    monkeypatch.setattr(relay, "ATTEMPTS", 3)
    monkeypatch.setattr(relay.asyncio, "sleep", _no_sleep)
    ok = await relay.announce("https://abc.trycloudflare.com", "cloudflared")
    assert ok is False
    assert len(sent) == 3


async def test_announce_never_raises_on_network_error(monkeypatch):
    class Boom:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *a, **k):
            raise OSError("no route")

    monkeypatch.setattr(relay, "httpx", type("M", (), {"AsyncClient": lambda **k: Boom()}))
    monkeypatch.setattr(relay, "ATTEMPTS", 2)
    monkeypatch.setattr(relay.asyncio, "sleep", _no_sleep)
    assert await relay.announce("https://abc.trycloudflare.com", "cloudflared") is False


async def _no_sleep(*_a, **_k):
    return None


def test_token_is_generated_once_and_stays_the_same(tmp_path, monkeypatch):
    monkeypatch.delenv("EXAM_RESULTS_TOKEN", raising=False)
    import bot.web.store as store
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    store._TOKEN = None
    first = get_token()
    assert len(first) >= 32
    assert first == get_token()          # ثابت داخل التشغيل الواحد
    store._TOKEN = None
    assert get_token() == first          # نفسه بعد إعادة التشغيل: محفوظ على القرص
    source = (ROOT / "bot" / "web" / "store.py").read_text(encoding="utf-8")
    assert "DEFAULT_READ_TOKEN" not in source
    # لا ثابت طويل يشبه السرّ في الملف
    assert not any(len(part) > 24 and part.isalnum() for part in source.replace('"', " ").split())


def test_env_overrides_the_default_token(monkeypatch):
    monkeypatch.setenv("EXAM_RESULTS_TOKEN", "from-env")
    assert get_token() == "from-env"
