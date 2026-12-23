from types import SimpleNamespace

from bot.services import quran_service
from bot.services.http import HttpError


async def test_resolve_audio_mp3quran_template(monkeypatch):
    quran_service._surah_audio_cache.clear()
    reciter = SimpleNamespace(id=9001, source="mp3quran", edition="https://cdn.example/{surah:03d}.mp3")
    url = await quran_service.resolve_surah_audio(reciter, 3)
    assert url == "https://cdn.example/003.mp3"


async def test_resolve_audio_quran_com(monkeypatch):
    quran_service._surah_audio_cache.clear()
    called = {}

    async def fake_get_json(url, **kwargs):
        called["url"] = url
        return {"audio_file": {"audio_url": "https://audio.example/1.mp3"}}

    monkeypatch.setattr(quran_service, "get_json", fake_get_json)
    reciter = SimpleNamespace(id=9002, source="quran_com", edition="2")
    url = await quran_service.resolve_surah_audio(reciter, 1)
    assert url == "https://audio.example/1.mp3"
    assert "chapter_recitations/2/1" in called["url"]


async def test_resolve_audio_alquran_cloud(monkeypatch):
    quran_service._surah_audio_cache.clear()

    async def fake_get_json(url, **kwargs):
        return {"data": {"audio": "https://cloud.example/surah1.mp3", "ayahs": []}}

    monkeypatch.setattr(quran_service, "get_json", fake_get_json)
    reciter = SimpleNamespace(id=9003, source="alquran_cloud", edition="ar.test")
    url = await quran_service.resolve_surah_audio(reciter, 1)
    assert url == "https://cloud.example/surah1.mp3"


async def test_resolve_audio_missing_raises(monkeypatch):
    quran_service._surah_audio_cache.clear()

    async def fake_get_json(url, **kwargs):
        return {"data": {"ayahs": []}}

    monkeypatch.setattr(quran_service, "get_json", fake_get_json)
    reciter = SimpleNamespace(id=9004, source="alquran_cloud", edition="ar.none")
    try:
        await quran_service.resolve_surah_audio(reciter, 5)
        assert False, "expected HttpError"
    except HttpError:
        pass


async def test_get_surah_and_page_verses(monkeypatch):
    async def fake_get_json(url, *, params=None, **kwargs):
        if params.get("chapter_number"):
            return {"verses": [
                {"verse_key": "1:1", "text_uthmani": "بِسْمِ ٱللَّهِ"},
                {"verse_key": "1:2", "text_uthmani": "ٱلْحَمْدُ لِلَّهِ"},
            ]}
        return {"verses": [{"verse_key": "2:255", "text_uthmani": "ٱللَّهُ لَا إِلَٰهَ"}]}

    monkeypatch.setattr(quran_service, "get_json", fake_get_json)
    verses = await quran_service.get_surah_verses(1)
    assert len(verses) == 2
    assert verses[0]["number"] == 1
    page = await quran_service.get_page_verses(42)
    assert page[0]["surah"] == 2
    assert page[0]["ayah"] == 255
    assert page[0]["surah_name"] == "البقرة"


async def test_get_tafsir_and_errors(monkeypatch):
    async def fake_get_json(url, **kwargs):
        return {"text": "تفسير ميسر"}

    monkeypatch.setattr(quran_service, "get_json", fake_get_json)
    assert await quran_service.get_tafsir(1, 1) == "تفسير ميسر"

    async def failing_get_json(url, **kwargs):
        raise HttpError("not found")

    monkeypatch.setattr(quran_service, "get_json", failing_get_json)
    assert await quran_service.get_tafsir(1, 1) is None
