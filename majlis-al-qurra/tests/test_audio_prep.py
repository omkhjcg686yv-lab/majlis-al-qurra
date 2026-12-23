"""تجهيز التلاوات الطويلة: اختيار المعدل، إعادة المحاولة، والتنظيف عند الفشل."""
from __future__ import annotations

from pathlib import Path

import pytest

from bot.services import actions_service as A


def test_pick_options_for_the_two_longest_surahs():
    # البقرة عند المنشاوي 8216 ثانية (125 ميجابايت) والحصري 11957 ثانية (191 ميجابايت)
    assert A.pick_mp3_options(8216.6) == (40, 44100)
    assert A.pick_mp3_options(11957.35) == (24, 22050)


def test_picked_bitrate_always_fits_under_the_telegram_limit():
    for duration in (60, 600, 1800, 3600, 7200, 8216.6, 11957.35, 20000, 23500):
        bitrate, _rate = A.pick_mp3_options(duration)
        estimated_bytes = bitrate * 1000 * duration / 8
        assert estimated_bytes <= A.SAFE_AUDIO_BYTES, (duration, bitrate)


def test_option_floor_and_ceiling():
    assert A._option_for(1000) == (320, 44100)
    assert A._option_for(5) == (16, 22050)
    assert A._option_for(31) == (24, 22050)


async def test_transcode_retries_with_a_lower_bitrate_when_too_big(tmp_path, monkeypatch):
    calls: list[int] = []

    async def fake_run(src, out, bitrate, sample_rate, timeout=A.TRANSCODE_TIMEOUT):
        calls.append(bitrate)
        out.write_bytes(b"\0" * (bitrate * 1_500_000))
        return True

    monkeypatch.setattr(A, "_run_ffmpeg", fake_run)
    out = tmp_path / "out.mp3"
    ok = await A._transcode("https://example.test/x.mp3", out, 11957.35)
    assert ok is True
    assert calls[0] == 24
    assert out.stat().st_size <= A.SAFE_AUDIO_BYTES

    # مدة متوسطة: المعدل الأول 112k ينتج في المحاولة الوهمية حجمًا فوق الحد،
    # فينزل تلقائيًا حتى يدخل تحته
    calls.clear()
    ok = await A._transcode("https://example.test/x.mp3", out, 3000.0)
    assert ok is True
    assert calls[0] == 112 and len(calls) >= 2
    assert out.stat().st_size <= A.SAFE_AUDIO_BYTES


async def test_small_file_is_sent_by_url_without_touching_ffmpeg(monkeypatch):
    async def fake_head(url):
        return 5 * 1024 * 1024

    def boom(*args, **kwargs):
        raise AssertionError("ffmpeg should not run for small files")

    monkeypatch.setattr(A, "_head_size", fake_head)
    monkeypatch.setattr(A, "_run_ffmpeg", boom)
    source, local, compressed = await A.prepare_audio_source("https://example.test/small.mp3")
    assert source == "https://example.test/small.mp3"
    assert local is None and compressed is False


async def test_missing_ffmpeg_gives_a_clear_message(monkeypatch):
    async def fake_head(url):
        return 131_473_974

    monkeypatch.setattr(A, "_head_size", fake_head)
    monkeypatch.setattr(A, "ffmpeg_ready", lambda: False)
    with pytest.raises(A.AudioPrepError) as exc:
        await A.prepare_audio_source("https://example.test/big.mp3")
    message = str(exc.value)
    assert "أداة الضغط" in message
    assert isinstance(exc.value, A.HttpError)


async def test_failed_preparation_leaves_no_temp_files(monkeypatch, tmp_path):
    tmp_dir = tmp_path / "majlis_audio"
    monkeypatch.setattr(A, "AUDIO_TMP_DIR", tmp_dir)

    async def fake_head(url):
        return 131_473_974

    async def fake_probe(source):
        return 8216.6

    async def fake_transcode(src, out, duration):
        return False

    async def fake_download(url, dest):
        # ملف كبير فعلاً حتى لا يُعدّ "صغيرًا بما يكفي" بعد التنزيل
        with dest.open("wb") as fh:
            fh.truncate(A.SAFE_AUDIO_BYTES + 1024)

    monkeypatch.setattr(A, "_head_size", fake_head)
    monkeypatch.setattr(A, "_probe_duration", fake_probe)
    monkeypatch.setattr(A, "_transcode", fake_transcode)
    monkeypatch.setattr(A, "_download_audio", fake_download)
    monkeypatch.setattr(A, "ffmpeg_ready", lambda: True)

    with pytest.raises(A.AudioPrepError):
        await A.prepare_audio_source("https://example.test/big.mp3")
    assert list(tmp_dir.glob("*")) == []


async def test_successful_transcode_keeps_only_the_output(monkeypatch, tmp_path):
    tmp_dir = tmp_path / "majlis_audio"
    monkeypatch.setattr(A, "AUDIO_TMP_DIR", tmp_dir)

    async def fake_head(url):
        return 191_343_486

    async def fake_probe(source):
        return 11957.35

    async def fake_transcode(src, out, duration):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\0" * 1024)
        return True

    monkeypatch.setattr(A, "_head_size", fake_head)
    monkeypatch.setattr(A, "_probe_duration", fake_probe)
    monkeypatch.setattr(A, "_transcode", fake_transcode)
    monkeypatch.setattr(A, "ffmpeg_ready", lambda: True)

    source, local, compressed = await A.prepare_audio_source("https://example.test/big.mp3")
    assert isinstance(source, Path) and local == source and compressed is True
    assert source.exists()
    assert [p.name for p in tmp_dir.glob("*")] == [source.name]
    A._cleanup_local(local)
    assert list(tmp_dir.glob("*")) == []
