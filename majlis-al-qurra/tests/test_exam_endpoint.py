"""نقطة استقبال نتائج الامتحان: التحقق، الحدود، والرسالة للمالك."""
from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer

from bot.web import exam_results


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


def test_validate_accepts_a_good_payload():
    data, reason = exam_results.validate(
        {"name": "عمر أحمد", "phone": "01012345678", "score": 17, "total": 50, "exam": "exam2"}
    )
    assert reason == ""
    assert data == {
        "name": "عمر أحمد",
        "phone": "01012345678",
        "exam": "exam2",
        "score": 17,
        "total": 50,
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "", "phone": "01012345678", "score": 1, "total": 2},
        {"name": "س", "phone": "01012345678", "score": 1, "total": 2},
        {"name": "طالب", "phone": "abc", "score": 1, "total": 2},
        {"name": "طالب", "phone": "01012345678", "score": 5, "total": 2},
        {"name": "طالب", "phone": "01012345678", "score": -1, "total": 2},
        {"name": "طالب", "phone": "01012345678", "score": 1, "total": 0},
        {"name": "طالب", "phone": "01012345678", "score": "x", "total": 2},
        {"name": "طالب", "phone": "01012345678", "score": 1, "total": 2, "exam": "a" * 60},
        "not a dict",
    ],
)
def test_validate_rejects_bad_payloads(payload):
    data, reason = exam_results.validate(payload)
    assert data is None
    assert reason == "invalid"


def test_rate_limiter_blocks_after_the_limit():
    limiter = exam_results.RateLimiter(limit=3, window=600)
    assert limiter.allow("phone", now=1000.0)
    assert limiter.allow("phone", now=1001.0)
    assert limiter.allow("phone", now=1002.0)
    assert not limiter.allow("phone", now=1003.0)
    # نافذة جديدة تسمح من جديد
    assert limiter.allow("phone", now=1700.0)


def test_result_message_carries_the_essentials():
    text = exam_results.result_message(
        {"name": "عمر", "phone": "01012345678", "exam": "exam2", "score": 17, "total": 50}
    )
    assert "عمر" in text
    assert "01012345678" in text
    assert "17 / 50" in text
    assert "exam2" in text


async def test_endpoint_delivers_and_refuses():
    bot = FakeBot()
    app = exam_results.build_app(bot, owner_id=7001)
    async with TestClient(TestServer(app)) as client:
        preflight = await client.options("/api/exam-result")
        assert preflight.status == 204
        assert preflight.headers["Access-Control-Allow-Origin"] == "*"

        good = await client.post(
            "/api/exam-result",
            json={"name": "عمر أحمد", "phone": "01012345678", "score": 17, "total": 50,
                  "exam": "exam2"},
        )
        assert good.status == 200
        assert (await good.json()) == {"ok": True}
        assert good.headers["Access-Control-Allow-Origin"] == "*"
        assert bot.sent and bot.sent[0][0] == 7001
        assert "17 / 50" in bot.sent[0][1]

        bad = await client.post("/api/exam-result", json={"name": "", "phone": "x"})
        assert bad.status == 400
        assert (await bad.json())["ok"] is False

        # نفس الهاتف مرة أخرى بسرعة: الحد يمنع الطوفان
        second = await client.post(
            "/api/exam-result",
            json={"name": "عمر أحمد", "phone": "01012345678", "score": 1, "total": 2,
                  "exam": "exam2"},
        )
        assert second.status == 200
        for _ in range(3):
            extra = await client.post(
                "/api/exam-result",
                json={"name": "عمر أحمد", "phone": "01012345678", "score": 1, "total": 2,
                      "exam": "exam2"},
            )
        assert extra.status == 429


async def test_endpoint_never_echoes_internals():
    class BrokenBot:
        async def send_message(self, *a, **k):
            raise RuntimeError("token 123:ABC failed")

    app = exam_results.build_app(BrokenBot(), owner_id=7001)
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/exam-result",
            json={"name": "طالب", "phone": "01012345678", "score": 1, "total": 2,
                  "exam": "exam2"},
        )
        assert response.status == 503
        body = await response.text()
        assert "token" not in body and "ABC" not in body
        assert (await response.json())["ok"] is False
