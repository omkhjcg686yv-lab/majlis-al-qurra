"""تصدير البيانات: الحزمة تحمل القاعدة والنتايج، والوصول إليها بالسرّ وحده."""
from __future__ import annotations

import json
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone

from aiohttp.test_utils import TestClient, TestServer

from bot.scheduler import backups
from bot.services import db_backup
from bot.web import exam_results
from bot.web.store import ResultStore


def _sqlite_file(path):
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO users (name) VALUES ('a'), ('b')")
        conn.commit()
    finally:
        conn.close()
    return path


def _prepare(tmp_path, monkeypatch):
    monkeypatch.setattr(db_backup, "data_dir", lambda: tmp_path)
    db_file = _sqlite_file(tmp_path / "live.db")

    async def fake_create_backup(session=None):
        return str(db_file)

    monkeypatch.setattr(db_backup, "create_backup", fake_create_backup)
    results = tmp_path / db_backup.EXAM_RESULTS_FILE
    results.write_text('{"name": "طالب", "score": 3}\n{"name": "طالبة", "score": 5}\n', encoding="utf-8")
    return db_file, results


async def test_archive_carries_database_results_and_manifest(tmp_path, monkeypatch):
    _prepare(tmp_path, monkeypatch)
    archive = await db_backup.create_archive()
    assert archive.exists()
    with zipfile.ZipFile(archive) as bundle:
        names = set(bundle.namelist())
        assert {"majlis.db", "exam_results.jsonl", "manifest.json"} <= names
        manifest = json.loads(bundle.read("manifest.json").decode("utf-8"))
    assert manifest["exam_results_rows"] == 2
    assert manifest["tables"]["users"] == 2
    assert manifest["database_bytes"] > 0


async def test_archive_works_without_exam_results(tmp_path, monkeypatch):
    _prepare(tmp_path, monkeypatch)
    (tmp_path / db_backup.EXAM_RESULTS_FILE).unlink()
    archive = await db_backup.create_archive()
    with zipfile.ZipFile(archive) as bundle:
        assert "majlis.db" in bundle.namelist()
        assert "exam_results.jsonl" not in bundle.namelist()
        manifest = json.loads(bundle.read("manifest.json").decode("utf-8"))
    assert manifest["exam_results_rows"] == 0


async def test_prune_keeps_the_newest_archives(tmp_path, monkeypatch):
    monkeypatch.setattr(db_backup, "data_dir", lambda: tmp_path)
    folder = tmp_path / "backups"
    folder.mkdir()
    for i in range(5):
        (folder / f"{db_backup.ARCHIVE_PREFIX}2026010{i}_000000.zip").write_bytes(b"x")
    db_backup.prune_archives(2)
    left = sorted(p.name for p in folder.glob("*.zip"))
    assert len(left) == 2
    assert left[-1] == f"{db_backup.ARCHIVE_PREFIX}20260104_000000.zip"


def test_next_run_is_later_than_now():
    tz = timezone.utc
    now = datetime(2026, 12, 31, 22, 0, tzinfo=tz)
    assert backups.next_run(now, 23, 30, tz) == datetime(2026, 12, 31, 23, 30, tzinfo=tz)
    late = datetime(2026, 12, 31, 23, 45, tzinfo=tz)
    assert backups.next_run(late, 23, 30, tz) == datetime(2027, 1, 1, 23, 30, tzinfo=tz)


async def test_backup_endpoint_needs_the_token(tmp_path, monkeypatch):
    _prepare(tmp_path, monkeypatch)
    app = exam_results.build_app(
        None,
        owner_id=7001,
        store=ResultStore(tmp_path / "rows.jsonl"),
        token="secret-token",
    )
    async with TestClient(TestServer(app)) as client:
        unauthorized = await client.get("/api/backup")
        assert unauthorized.status == 401
        ok = await client.get("/api/backup", headers={"Authorization": "Bearer secret-token"})
        assert ok.status == 200
        assert ok.headers["Content-Type"] == "application/zip"
        body = await ok.read()
        assert body[:2] == b"PK"


def test_export_timezone_is_cairo_not_the_bot_default(monkeypatch):
    """التصدير ٢٣:٣٠ القاهرة، لا ٢٣:٣٠ الرياض (فرق ساعتين)."""
    monkeypatch.delenv("BACKUP_TZ", raising=False)
    tz = backups._tz()
    assert getattr(tz, "key", "") == "Africa/Cairo"
    now = datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)  # ٢٢:٠٠ القاهرة
    target = backups.next_run(now, 23, 30, tz)
    assert target.astimezone(timezone.utc) == datetime(2026, 12, 31, 21, 30, tzinfo=timezone.utc)
