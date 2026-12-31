"""إرجاع النتايج بعد deploy: بالسرّ وحده، وبلا تكرار."""
from __future__ import annotations

from aiohttp.test_utils import TestClient, TestServer

from bot.web import exam_results
from bot.web.store import ResultStore

TOKEN = "import-secret"


async def _client(tmp_path):
    app = exam_results.build_app(
        None, owner_id=7001, store=ResultStore(tmp_path / "rows.jsonl"), token=TOKEN
    )
    return TestClient(TestServer(app))


ROWS = [
    {"name": "طالب أول", "phone": "01011111111", "score": 12, "total": 30, "exam": "arabic-2026-12-31"},
    {"name": "طالبة تانية", "phone": "01022222222", "score": 25, "total": 30, "exam": "arabic-2026-12-31"},
]


async def test_import_needs_the_token(tmp_path):
    async with await _client(tmp_path) as client:
        response = await client.post("/api/exam-results/import", json={"rows": ROWS})
        assert response.status == 401


async def test_import_adds_then_skips_duplicates(tmp_path):
    async with await _client(tmp_path) as client:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        first = await client.post("/api/exam-results/import", json={"rows": ROWS}, headers=headers)
        assert first.status == 200
        body = await first.json()
        assert body == {"ok": True, "imported": 2, "skipped": 0}

        again = await client.post("/api/exam-results/import", json={"rows": ROWS}, headers=headers)
        assert (await again.json()) == {"ok": True, "imported": 0, "skipped": 2}

        listed = await client.get("/api/exam-results?since=0", headers=headers)
        rows = (await listed.json())["rows"]
        assert [row["name"] for row in rows] == ["طالب أول", "طالبة تانية"]


async def test_import_rejects_a_bad_row(tmp_path):
    async with await _client(tmp_path) as client:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        bad = {"rows": [{"name": "", "phone": "01011111111", "score": 1, "total": 2}]}
        response = await client.post("/api/exam-results/import", json=bad, headers=headers)
        assert response.status == 400


async def test_submit_still_refuses_an_oversized_body(tmp_path):
    async with await _client(tmp_path) as client:
        payload = {"name": "طالب", "phone": "01011111111", "score": 1, "total": 2, "exam": "x" * 5000}
        response = await client.post("/api/exam-result", json=payload)
        assert response.status == 413
