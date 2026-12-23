"""اختبارات تعبئة الأحاديث في الخلفية عند الإقلاع."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import func, select

import bot.services.hadith_bootstrap as bootstrap
from bot.database.models import Hadith


async def _count(session_factory) -> int:
    async with session_factory() as s:
        return (await s.execute(select(func.count(Hadith.id)))).scalar_one()


def _fake_importer(calls: list, rows_to_add: int = 5, boom: bool = False):
    async def _import(session, data_dir=None, download=True, batch_size=500):
        calls.append(str(data_dir))
        if boom:
            raise RuntimeError("network is down")
        for i in range(rows_to_add):
            session.add(Hadith(book="صحيح البخاري", number=f"fake-{i}", text="نص", source="صحيح البخاري"))
        await session.commit()
        return {"added": rows_to_add, "skipped_existing": 0, "books": {"صحيح البخاري": rows_to_add}}

    return _import


async def test_import_runs_when_library_is_below_threshold(session_factory, monkeypatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(bootstrap, "import_kutub_tisaa", _fake_importer(calls))
    monkeypatch.setenv("HADITH_DATA_DIR", str(tmp_path / "src"))
    stats = await bootstrap.ensure_hadith_library(session_factory)
    assert calls, "يجب أن يبدأ الاستيراد عندما تكون المكتبة فارغة"
    assert stats["added"] == 5
    assert await _count(session_factory) == 5


async def test_import_skipped_when_library_is_full(session_factory, monkeypatch, tmp_path):
    async with session_factory() as s:
        for i in range(bootstrap.HADITH_MIN_ROWS):
            s.add(Hadith(book="صحيح مسلم", number=f"n{i}", text="نص", source="صحيح مسلم"))
        await s.commit()
    calls: list = []
    monkeypatch.setattr(bootstrap, "import_kutub_tisaa", _fake_importer(calls))
    monkeypatch.setenv("HADITH_DATA_DIR", str(tmp_path / "src"))
    result = await bootstrap.ensure_hadith_library(session_factory)
    assert result is None
    assert calls == []


async def test_import_failure_is_contained(session_factory, monkeypatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(bootstrap, "import_kutub_tisaa", _fake_importer(calls, boom=True))
    monkeypatch.setenv("HADITH_DATA_DIR", str(tmp_path / "src"))
    result = await bootstrap.ensure_hadith_library(session_factory)  # لا يرفع استثناءً
    assert result is None
    assert await _count(session_factory) == 0


async def test_data_dir_prefers_writable_persistent_path(session_factory, monkeypatch, tmp_path):
    target = tmp_path / "data" / "hadith_src"
    monkeypatch.setattr(bootstrap, "PERSISTENT_DATA_DIR", target)
    monkeypatch.delenv("HADITH_DATA_DIR", raising=False)
    resolved = bootstrap.resolve_data_dir()
    assert resolved == target
    assert resolved.is_dir()


async def test_data_dir_falls_back_when_persistent_path_is_unusable(monkeypatch):
    bad = Path("/proc/definitely-not-writable/hadith")
    monkeypatch.setattr(bootstrap, "PERSISTENT_DATA_DIR", bad)
    monkeypatch.delenv("HADITH_DATA_DIR", raising=False)
    resolved = bootstrap.resolve_data_dir()
    assert resolved != bad
