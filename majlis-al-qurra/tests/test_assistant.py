import json
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import func, select

from bot.ai.assistant import (
    AIDisabledError,
    AILimitError,
    AIError,
    ask,
    get_ai_settings,
    reset_conversation,
)
from bot.config.settings import get_settings
from bot.database.models import AIConversation, AIMessage, AIUsage, AppSetting


def _set_env(monkeypatch, *, api_key: str = "sk-test-key"):
    monkeypatch.setenv("OPENAI_API_KEY", api_key)
    get_settings.cache_clear()


async def test_ask_disabled_in_admin_settings(session, user, monkeypatch):
    _set_env(monkeypatch)
    session.add(AppSetting(key="ai", value={"enabled": False}))
    await session.commit()
    with pytest.raises(AIDisabledError):
        await ask(session, user.id, "ما أعظم سورة؟")


async def test_ask_requires_openai_key(session, user, monkeypatch):
    _set_env(monkeypatch, api_key="")
    with pytest.raises(AIDisabledError):
        await ask(session, user.id, "ما أعظم سورة؟")


async def test_ask_daily_limit(session, user, monkeypatch):
    _set_env(monkeypatch)
    today = datetime.now(timezone.utc).date()
    session.add(AIUsage(user_id=user.id, day=today, messages=30))
    await session.commit()
    with pytest.raises(AILimitError):
        await ask(session, user.id, "سؤال جديد")


async def test_ask_success_saves_history_and_usage(session, user, monkeypatch):
    _set_env(monkeypatch)

    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [{"message": {"content": "أعظم سورة هي الفاتحة."}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 12},
            }

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return FakeResponse()

    monkeypatch.setattr("bot.ai.assistant.httpx.AsyncClient", FakeClient)
    answer, conv = await ask(session, user.id, "ما أعظم سورة في القرآن؟")
    await session.commit()
    assert "الفاتحة" in answer
    assert conv.title == "ما أعظم سورة في القرآن؟"
    assert captured["url"].endswith("/chat/completions")
    assert captured["headers"]["Authorization"] == "Bearer sk-test-key"
    # system prompt rules present in request
    assert "لا تخترع أحاديث" in captured["json"]["messages"][0]["content"]
    msgs = (await session.execute(select(AIMessage))).scalars().all()
    assert {m.role for m in msgs} == {"user", "assistant"}
    usage = (await session.execute(select(AIUsage).where(AIUsage.user_id == user.id))).scalar_one()
    assert usage.messages == 1
    assert usage.prompt_tokens == 50
    assert usage.completion_tokens == 12


async def test_ask_http_error_maps_to_arabic(session, user, monkeypatch):
    _set_env(monkeypatch)

    class FakeResponse:
        status_code = 401
        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")

        def raise_for_status(self):
            raise httpx.HTTPStatusError("unauthorized", request=self.request, response=self)

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr("bot.ai.assistant.httpx.AsyncClient", FakeClient)
    with pytest.raises(AIError) as exc_info:
        await ask(session, user.id, "سؤال")
    assert "OPENAI_API_KEY" in str(exc_info.value)


async def test_ask_insufficient_quota_message(session, user, monkeypatch):
    _set_env(monkeypatch)

    class FakeResponse:
        status_code = 429
        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")

        def raise_for_status(self):
            raise httpx.HTTPStatusError("quota", request=self.request, response=self)

        def json(self):
            return {"error": {"code": "credit_balance_exhausted", "type": "insufficient_quota"}}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr("bot.ai.assistant.httpx.AsyncClient", FakeClient)
    with pytest.raises(AIError) as exc_info:
        await ask(session, user.id, "سؤال")
    assert "رصيد" in str(exc_info.value)


async def test_reset_conversation_deactivates_old(session, user):
    first = await reset_conversation(session, user.id)
    await session.commit()
    second = await reset_conversation(session, user.id)
    await session.commit()
    rows = (await session.execute(select(AIConversation))).scalars().all()
    assert len(rows) == 2
    active = [r for r in rows if r.is_active]
    assert len(active) == 1
    assert active[0].id == second.id
    assert active[0].id != first.id


async def test_ai_settings_override(session):
    session.add(AppSetting(key="ai", value={"model": "gpt-4o", "daily_limit": 5}))
    await session.commit()
    ai = await get_ai_settings(session)
    assert ai["model"] == "gpt-4o"
    assert ai["daily_limit"] == 5
    assert ai["enabled"] is True
