"""توكن قراءة النتائج: ثابت بين الإقلاعات، والبيئة تتقدّم عليه."""
from __future__ import annotations

from bot.web import store


def _fresh(tmp_path, monkeypatch):
    monkeypatch.delenv("EXAM_RESULTS_TOKEN", raising=False)
    monkeypatch.setattr(store, "_TOKEN", None)
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)


async def test_token_is_stored_and_reused(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    first = store.get_token()
    assert len(first) >= 32
    assert (tmp_path / store.TOKEN_FILE).read_text(encoding="utf-8").strip() == first

    monkeypatch.setattr(store, "_TOKEN", None)  # إقلاع جديد: الذاكرة فاضية
    assert store.get_token() == first


async def test_env_var_wins(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    monkeypatch.setenv("EXAM_RESULTS_TOKEN", "fixed-secret")
    assert store.get_token() == "fixed-secret"
    assert not (tmp_path / store.TOKEN_FILE).exists()


async def test_unwritable_dir_still_returns_token(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)

    def boom(*args, **kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(store.Path, "write_text", boom)
    token = store.get_token()
    assert len(token) >= 32
