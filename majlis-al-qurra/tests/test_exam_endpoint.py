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


async def _client(tmp_path, token="secret-token", store=None):
    from bot.web.store import ResultStore
    app = exam_results.build_app(
        None, owner_id=7001,
        store=store if store is not None else ResultStore(tmp_path / "rows.jsonl"),
        token=token,
    )
    return TestClient(TestServer(app))


GOOD = {"name": "عمر أحمد", "phone": "01012345678", "score": 17, "total": 50, "exam": "exam2"}


async def test_submission_is_stored_and_returned(tmp_path):
    async with await _client(tmp_path) as client:
        preflight = await client.options("/api/exam-result")
        assert preflight.status == 204
        assert preflight.headers["Access-Control-Allow-Origin"] == "*"

        good = await client.post("/api/exam-result", json=GOOD)
        assert good.status == 200
        assert (await good.json()) == {"ok": True}
        assert good.headers["Access-Control-Allow-Origin"] == "*"

        read = await client.get(
            "/api/exam-results", headers={"Authorization": "Bearer secret-token"}
        )
        assert read.status == 200
        body = await read.json()
        assert body["ok"] is True
        assert body["count"] == 1
        row = body["rows"][0]
        assert row["id"] == 1
        assert row["name"] == "عمر أحمد"
        assert row["phone"] == "01012345678"
        assert row["score"] == 17 and row["total"] == 50
        assert row["submitted_at"]
        assert body["next_cursor"] == 1


async def test_reads_need_the_bearer_secret(tmp_path):
    async with await _client(tmp_path) as client:
        assert (await client.get("/api/exam-results")).status == 401
        wrong = await client.get(
            "/api/exam-results", headers={"Authorization": "Bearer nope"}
        )
        assert wrong.status == 401
        assert (await wrong.json())["error"] == "unauthorized"


async def test_cursor_is_idempotent_and_ordered(tmp_path):
    async with await _client(tmp_path) as client:
        for i in range(3):
            payload = dict(GOOD, phone=f"0101234567{i}")
            assert (await client.post("/api/exam-result", json=payload)).status == 200
        first = await client.get(
            "/api/exam-results?since=0&limit=2",
            headers={"Authorization": "Bearer secret-token"},
        )
        body = await first.json()
        assert [r["id"] for r in body["rows"]] == [1, 2]
        assert body["has_more"] is True
        # نفس المؤشر يعطي نفس الصفوف تمامًا
        again = await client.get(
            "/api/exam-results?since=0&limit=2",
            headers={"Authorization": "Bearer secret-token"},
        )
        assert (await again.json())["rows"] == body["rows"]
        rest = await client.get(
            f"/api/exam-results?since={body['next_cursor']}",
            headers={"Authorization": "Bearer secret-token"},
        )
        rest_body = await rest.json()
        assert [r["id"] for r in rest_body["rows"]] == [3]
        assert rest_body["has_more"] is False


async def test_results_survive_a_restart(tmp_path):
    from bot.web.store import ResultStore
    path = tmp_path / "rows.jsonl"
    async with await _client(tmp_path, store=ResultStore(path)) as client:
        assert (await client.post("/api/exam-result", json=GOOD)).status == 200
    reopened = ResultStore(path)
    assert len(reopened) == 1
    assert reopened.rows_since(0, 10)[0]["name"] == "عمر أحمد"


async def test_endpoint_never_echoes_internals(tmp_path):
    from bot.web.store import ResultStore

    class BrokenStore(ResultStore):
        async def add(self, data, submitted_at):
            raise RuntimeError("token 123:ABC failed")

    async with await _client(tmp_path, store=BrokenStore(tmp_path / "x.jsonl")) as client:
        response = await client.post("/api/exam-result", json=GOOD)
        assert response.status == 503
        body = await response.text()
        assert "token" not in body and "ABC" not in body
        assert (await response.json())["ok"] is False


async def test_submission_does_not_depend_on_telegram(tmp_path):
    """لا يوجد أي إرسال تيليجرام في مسار التسليم: البوت غائب والنتيجة تُقبل."""
    async with await _client(tmp_path) as client:
        for i in range(3):
            payload = dict(GOOD, phone=f"0109999999{i}")
            assert (await client.post("/api/exam-result", json=payload)).status == 200


async def test_delete_removes_a_row_and_persists(tmp_path):
    async with await _client(tmp_path) as client:
        for i in range(3):
            payload = dict(GOOD, phone=f"0101234567{i}")
            assert (await client.post("/api/exam-result", json=payload)).status == 200

        deleted = await client.delete(
            "/api/exam-results/2", headers={"Authorization": "Bearer secret-token"}
        )
        assert deleted.status == 200
        assert (await deleted.json()) == {"ok": True, "deleted": 2}

        remaining = await client.get(
            "/api/exam-results", headers={"Authorization": "Bearer secret-token"}
        )
        ids = [row["id"] for row in (await remaining.json())["rows"]]
        assert ids == [1, 3]

    # الحذف مكتوب على القرص: مخزن جديد يقرأ نفس الملف لا يرى الصف
    from bot.web.store import ResultStore

    reloaded = ResultStore(tmp_path / "rows.jsonl")
    assert [row["id"] for row in reloaded._rows] == [1, 3]


async def test_delete_missing_row_is_404(tmp_path):
    async with await _client(tmp_path) as client:
        missing = await client.delete(
            "/api/exam-results/999", headers={"Authorization": "Bearer secret-token"}
        )
        assert missing.status == 404
        body = await missing.json()
        assert body["error"] == "not_found"
        assert "999" in body["message"]


async def test_delete_requires_the_token(tmp_path):
    async with await _client(tmp_path) as client:
        assert (await client.post("/api/exam-result", json=GOOD)).status == 200
        assert (await client.delete("/api/exam-results/1")).status == 401
        wrong = await client.delete(
            "/api/exam-results/1", headers={"Authorization": "Bearer nope"}
        )
        assert wrong.status == 401
        still_there = await client.get(
            "/api/exam-results", headers={"Authorization": "Bearer secret-token"}
        )
        assert (await still_there.json())["count"] == 1
