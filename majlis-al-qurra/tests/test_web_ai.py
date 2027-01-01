"""مساعد المنصة: تحقق السؤال، حدود الطلبات، CORS للنطاق وحده، وأخطاء Gemini."""
from __future__ import annotations

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

from bot.config.settings import get_settings
from bot.web import ai_assistant

ORIGIN = {"Origin": ai_assistant.PLATFORM_ORIGIN}
FOREIGN = {"Origin": "https://example.com"}
QUESTION = {"question": "إيه أفضل طريقة لمراجعة حفظ جزء عم؟", "session_id": "sess-1234"}


def _set_key(monkeypatch, key: str = "test-key"):
    monkeypatch.setenv("GEMINI_API_KEY", key)
    monkeypatch.setenv("GOOGLE_API_KEY", "")
    get_settings.cache_clear()


async def _client():
    return TestClient(TestServer(ai_assistant.build_ai_app()))


def test_clean_question_trims_and_limits():
    assert ai_assistant.clean_question("  إيه   معنى الصبر  ") == "إيه معنى الصبر"
    assert ai_assistant.clean_question("ا") == ""
    assert ai_assistant.clean_question("س" * 5000) == ""
    assert ai_assistant.clean_question(None) == ""
    assert ai_assistant.clean_question(42) == ""


def test_clean_session_falls_back_when_odd():
    assert ai_assistant.clean_session("sess-1234", "1.2.3.4") == "sess-1234"
    assert ai_assistant.clean_session("bad session!", "1.2.3.4") == "1.2.3.4"
    assert ai_assistant.clean_session(None, "1.2.3.4") == "1.2.3.4"


def test_extract_text_reads_gemini_shape():
    data = {"candidates": [{"content": {"parts": [{"text": "جزء أول"}, {"text": "وجزء تاني"}]}}]}
    assert ai_assistant._extract_text(data) == "جزء أول وجزء تاني"
    assert ai_assistant._extract_text({}) == ""
    assert ai_assistant._extract_text({"candidates": []}) == ""


async def test_preflight_is_allowed_for_platform_origin_only():
    async with await _client() as client:
        ok = await client.options("/api/ai", headers=ORIGIN)
        assert ok.status == 204
        assert ok.headers["Access-Control-Allow-Origin"] == ai_assistant.PLATFORM_ORIGIN

        foreign = await client.options("/api/ai", headers=FOREIGN)
        assert "Access-Control-Allow-Origin" not in foreign.headers


async def test_answer_is_returned_with_platform_cors(monkeypatch):
    _set_key(monkeypatch)

    async def fake_ask(question, *, key, model):
        assert key == "test-key"
        assert "مراجعة" in question
        return "قسّم الحفظ لمقاطع صغيرة وراجعها في الصلاة."

    monkeypatch.setattr(ai_assistant, "ask_gemini", fake_ask)
    async with await _client() as client:
        resp = await client.post("/api/ai", json=QUESTION, headers=ORIGIN)
        assert resp.status == 200
        body = await resp.json()
        assert body["ok"] is True
        assert body["answer"].startswith("قسّم الحفظ")
        assert resp.headers["Access-Control-Allow-Origin"] == ai_assistant.PLATFORM_ORIGIN


async def test_foreign_origin_gets_no_cors_on_post(monkeypatch):
    _set_key(monkeypatch)

    async def fake_ask(question, *, key, model):
        return "تمام"

    monkeypatch.setattr(ai_assistant, "ask_gemini", fake_ask)
    async with await _client() as client:
        resp = await client.post("/api/ai", json=QUESTION, headers=FOREIGN)
        assert "Access-Control-Allow-Origin" not in resp.headers


async def test_bad_questions_are_rejected_before_any_call(monkeypatch):
    _set_key(monkeypatch)

    async def boom(*args, **kwargs):  # pragma: no cover - لا يُفترض أن يُنادى
        raise AssertionError("Gemini must not be called for an invalid question")

    monkeypatch.setattr(ai_assistant, "ask_gemini", boom)
    async with await _client() as client:
        assert (await client.post("/api/ai", json={"question": "ا"}, headers=ORIGIN)).status == 400
        assert (await client.post("/api/ai", json={}, headers=ORIGIN)).status == 400
        assert (await client.post("/api/ai", data="x", headers=ORIGIN)).status == 400
        long = {"question": "a" * 700, "session_id": "sess-1234"}
        assert (await client.post("/api/ai", json=long, headers=ORIGIN)).status == 400
        huge = {"question": "a" * 5000, "session_id": "sess-1234"}
        assert (await client.post("/api/ai", json=huge, headers=ORIGIN)).status == 413


async def test_missing_key_reports_unavailable(monkeypatch):
    _set_key(monkeypatch, key="")
    async with await _client() as client:
        resp = await client.post("/api/ai", json=QUESTION, headers=ORIGIN)
        assert resp.status == 503
        assert (await resp.json())["error"] == "unavailable"


async def test_session_limit_blocks_extra_questions(monkeypatch):
    _set_key(monkeypatch)

    async def fake_ask(question, *, key, model):
        return "جواب"

    monkeypatch.setattr(ai_assistant, "ask_gemini", fake_ask)
    limit, _window = ai_assistant.SESSION_LIMIT
    async with await _client() as client:
        statuses = []
        for _ in range(limit + 1):
            resp = await client.post("/api/ai", json=QUESTION, headers=ORIGIN)
            statuses.append(resp.status)
        assert statuses[:limit] == [200] * limit
        assert statuses[-1] == 429


async def test_upstream_timeout_is_504(monkeypatch):
    _set_key(monkeypatch)

    async def slow(*args, **kwargs):
        raise httpx.TimeoutException("slow")

    monkeypatch.setattr(ai_assistant, "ask_gemini", slow)
    async with await _client() as client:
        resp = await client.post("/api/ai", json=QUESTION, headers=ORIGIN)
        assert resp.status == 504


async def test_upstream_quota_and_errors_are_mapped(monkeypatch):
    _set_key(monkeypatch)
    request = httpx.Request("POST", "https://generativelanguage.googleapis.com/x")

    async def quota(*args, **kwargs):
        raise httpx.HTTPStatusError("quota", request=request, response=httpx.Response(429, request=request))

    monkeypatch.setattr(ai_assistant, "ask_gemini", quota)
    async with await _client() as client:
        assert (await client.post("/api/ai", json=QUESTION, headers=ORIGIN)).status == 429

    async def broken(*args, **kwargs):
        raise httpx.HTTPStatusError("boom", request=request, response=httpx.Response(500, request=request))

    monkeypatch.setattr(ai_assistant, "ask_gemini", broken)
    async with await _client() as client:
        resp = await client.post("/api/ai", json=QUESTION, headers=ORIGIN)
        assert resp.status == 502


async def test_empty_answer_returns_polite_fallback(monkeypatch):
    _set_key(monkeypatch)

    async def blocked(question, *, key, model):
        return ""

    monkeypatch.setattr(ai_assistant, "ask_gemini", blocked)
    async with await _client() as client:
        resp = await client.post("/api/ai", json=QUESTION, headers=ORIGIN)
        body = await resp.json()
        assert resp.status == 200
        assert body["answer"] == ai_assistant.REFUSAL


async def test_ai_route_is_mounted_on_the_web_app():
    from bot.web import exam_results

    app = exam_results.build_app(None, owner_id=7001, token="t")
    paths = {(r.method, r.resource.canonical) for r in app.router.routes()}
    assert ("POST", "/api/ai") in paths
    assert ("OPTIONS", "/api/ai") in paths
