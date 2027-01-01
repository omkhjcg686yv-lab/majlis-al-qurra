"""إرجاع النتايج بعد deploy: بالسرّ وحده، بلا تكرار، وبتاريخ التسليم الأصلي."""
from __future__ import annotations

from aiohttp.test_utils import TestClient, TestServer

from bot.web import exam_results
from bot.web.store import ResultStore

TOKEN = "import-secret"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


async def _client(tmp_path):
    app = exam_results.build_app(
        None, owner_id=7001, store=ResultStore(tmp_path / "rows.jsonl"), token=TOKEN
    )
    return TestClient(TestServer(app))


ROWS = [
    {
        "name": "طالب أول",
        "phone": "01011111111",
        "score": 12,
        "total": 30,
        "exam": "arabic-2026-12-31",
        "submitted_at": "2026-12-31T21:05:00+02:00",
    },
    {
        "name": "طالبة تانية",
        "phone": "01022222222",
        "score": 25,
        "total": 30,
        "exam": "arabic-2026-12-31",
        "submitted_at": "2026-12-31T22:18:00+02:00",
    },
]


async def test_import_needs_the_token(tmp_path):
    async with await _client(tmp_path) as client:
        response = await client.post("/api/exam-results/import", json={"rows": ROWS})
        assert response.status == 401


async def test_import_keeps_the_original_submitted_at(tmp_path):
    async with await _client(tmp_path) as client:
        response = await client.post("/api/exam-results/import", json={"rows": ROWS}, headers=AUTH)
        assert response.status == 200
        assert await response.json() == {"ok": True, "imported": 2, "updated": 0, "skipped": 0}
        listed = await client.get("/api/exam-results?since=0", headers=AUTH)
        rows = (await listed.json())["rows"]
        assert [row["submitted_at"] for row in rows] == [
            "2026-12-31T21:05:00+02:00",
            "2026-12-31T22:18:00+02:00",
        ]


async def test_reimport_fixes_the_date_instead_of_skipping(tmp_path):
    async with await _client(tmp_path) as client:
        wrong = [dict(ROWS[0], submitted_at="2027-01-01T00:30:00+02:00")]
        await client.post("/api/exam-results/import", json={"rows": wrong}, headers=AUTH)
        fixed = await client.post("/api/exam-results/import", json={"rows": ROWS}, headers=AUTH)
        assert await fixed.json() == {"ok": True, "imported": 1, "updated": 1, "skipped": 0}
        listed = await client.get("/api/exam-results?since=0", headers=AUTH)
        rows = (await listed.json())["rows"]
        by_name = {row["name"]: row["submitted_at"] for row in rows}
        assert by_name["طالب أول"] == "2026-12-31T21:05:00+02:00"


async def test_reimport_with_same_date_is_skipped(tmp_path):
    async with await _client(tmp_path) as client:
        await client.post("/api/exam-results/import", json={"rows": ROWS}, headers=AUTH)
        again = await client.post("/api/exam-results/import", json={"rows": ROWS}, headers=AUTH)
        assert await again.json() == {"ok": True, "imported": 0, "updated": 0, "skipped": 2}


async def test_missing_or_bad_date_falls_back_to_import_time(tmp_path):
    async with await _client(tmp_path) as client:
        rows = [
            dict(ROWS[0], submitted_at=""),
            dict(ROWS[1], submitted_at="not-a-date"),
        ]
        response = await client.post("/api/exam-results/import", json={"rows": rows}, headers=AUTH)
        assert (await response.json())["imported"] == 2
        listed = await client.get("/api/exam-results?since=0", headers=AUTH)
        for row in (await listed.json())["rows"]:
            assert row["submitted_at"].startswith("20")
            assert "T" in row["submitted_at"]


async def test_empty_exam_name_stays_empty(tmp_path):
    async with await _client(tmp_path) as client:
        rows = [dict(ROWS[0], exam="")]
        await client.post("/api/exam-results/import", json={"rows": rows}, headers=AUTH)
        listed = await client.get("/api/exam-results?since=0", headers=AUTH)
        assert (await listed.json())["rows"][0]["exam"] == ""


async def test_public_submit_still_labels_a_missing_exam(tmp_path):
    async with await _client(tmp_path) as client:
        payload = {"name": "طالب", "phone": "01033333333", "score": 3, "total": 5}
        assert (await client.post("/api/exam-result", json=payload)).status == 200
        listed = await client.get("/api/exam-results?since=0", headers=AUTH)
        assert (await listed.json())["rows"][0]["exam"] == "exam"


async def test_import_rejects_a_bad_row(tmp_path):
    async with await _client(tmp_path) as client:
        bad = {"rows": [{"name": "", "phone": "01011111111", "score": 1, "total": 2}]}
        assert (await client.post("/api/exam-results/import", json=bad, headers=AUTH)).status == 400


async def test_submit_still_refuses_an_oversized_body(tmp_path):
    async with await _client(tmp_path) as client:
        payload = {"name": "طالب", "phone": "01011111111", "score": 1, "total": 2, "exam": "x" * 5000}
        assert (await client.post("/api/exam-result", json=payload)).status == 413


async def test_health_reports_backup_status(tmp_path):
    async with await _client(tmp_path) as client:
        body = await (await client.get("/health")).json()
        assert body["ok"] is True
        assert "backup" in body
        assert set(body["backup"]) >= {"last_attempt_at", "last_success_at", "last_error"}
