"""تسليم التلاوات: إذا عجز تيليجرام عن جلب الرابط ينزّلها البوت ويرفعها بنفسه."""
from __future__ import annotations

from pathlib import Path

import pytest
from aiogram.exceptions import TelegramBadRequest

from bot.services import actions_service as A


class FakeMessage:
    def __init__(self, fail_url_once: str | None = None):
        self.calls: list[object] = []
        self.fail_url_once = fail_url_once
        self._failed = False

    async def answer_audio(self, **kwargs):
        audio = kwargs.get("audio")
        self.calls.append(audio)
        if (
            self.fail_url_once
            and isinstance(audio, str)
            and not self._failed
        ):
            self._failed = True
            raise TelegramBadRequest(
                method=None, message=self.fail_url_once
            )
        return object()


def _bad(message: str) -> TelegramBadRequest:
    return TelegramBadRequest(method=None, message=message)


async def test_url_fetch_failure_falls_back_to_upload(tmp_path, monkeypatch):
    msg = FakeMessage(fail_url_once="Bad Request: failed to get HTTP URL content")
    downloaded: list[Path] = []

    async def fake_head(url):
        return 5 * 1024 * 1024

    async def fake_download(url, dest: Path):
        downloaded.append(dest)
        dest.write_bytes(b"x" * 1024)

    monkeypatch.setattr(A, "_head_size", fake_head)
    monkeypatch.setattr(A, "_download_audio", fake_download)
    monkeypatch.setattr(A, "AUDIO_TMP_DIR", tmp_path)

    sent, local = await A.send_audio_smart(
        msg, "https://cdn.example/002.mp3", title="سورة البقرة",
        performer="عبد الباسط", caption="c", filename="x.mp3",
    )
    assert len(msg.calls) == 2
    assert msg.calls[0] == "https://cdn.example/002.mp3"   # المحاولة الأولى بالرابط
    assert isinstance(msg.calls[1], A.FSInputFile)          # ثم الرفع من الخادم
    assert downloaded, "كان يجب تنزيل الملف محليًا"
    assert local is not None and Path(local).exists()
    A._cleanup_local(local)
    assert not Path(local).exists()


async def test_other_telegram_errors_are_not_retried(monkeypatch):
    msg = FakeMessage(fail_url_once="Bad Request: chat not found")

    async def fake_head(url):
        return 5 * 1024 * 1024

    monkeypatch.setattr(A, "_head_size", fake_head)

    with pytest.raises(TelegramBadRequest):
        await A.send_audio_smart(
            msg, "https://cdn.example/002.mp3", title="t", performer="p",
            caption="c", filename="x.mp3",
        )
    assert len(msg.calls) == 1


async def test_force_local_downloads_instead_of_returning_url(tmp_path, monkeypatch):
    async def fake_head(url):
        return 3 * 1024 * 1024

    async def fake_download(url, dest: Path):
        dest.write_bytes(b"y" * 2048)

    monkeypatch.setattr(A, "_head_size", fake_head)
    monkeypatch.setattr(A, "_download_audio", fake_download)
    monkeypatch.setattr(A, "AUDIO_TMP_DIR", tmp_path)

    source, local, compressed = await A.prepare_audio_source(
        "https://cdn.example/003.mp3", force_local=True
    )
    assert isinstance(source, Path) and source.exists()
    assert local == source and compressed is False
    A._cleanup_local(local)


async def test_small_file_still_uses_url_by_default(monkeypatch):
    async def fake_head(url):
        return 3 * 1024 * 1024

    def boom(*args, **kwargs):
        raise AssertionError("لا تنزيل ولا ffmpeg للملفات الصغيرة")

    monkeypatch.setattr(A, "_head_size", fake_head)
    monkeypatch.setattr(A, "_download_audio", boom)

    source, local, compressed = await A.prepare_audio_source("https://cdn.example/004.mp3")
    assert source == "https://cdn.example/004.mp3"
    assert local is None and compressed is False


def test_size_errors_cover_telegram_underscore_form():
    assert A.is_size_error("bad request: file_too_big")
    assert A.is_size_error("bad request: file is too big")
    assert A.is_size_error("request entity too large")
    assert not A.is_size_error("bad request: chat not found")


async def test_size_error_on_url_send_retries_with_upload(tmp_path, monkeypatch):
    msg = FakeMessage(fail_url_once="Bad Request: FILE_TOO_BIG")

    async def fake_head(url):
        return 40 * 1024 * 1024

    async def fake_download(url, dest: Path):
        dest.write_bytes(b"z" * 1024)

    monkeypatch.setattr(A, "_head_size", fake_head)
    monkeypatch.setattr(A, "_download_audio", fake_download)
    monkeypatch.setattr(A, "AUDIO_TMP_DIR", tmp_path)

    _sent, local = await A.send_audio_smart(
        msg, "https://cdn.example/002.mp3", title="t", performer="p",
        caption="c", filename="x.mp3",
    )
    assert len(msg.calls) == 2
    assert isinstance(msg.calls[1], A.FSInputFile)
    A._cleanup_local(local)
