"""خدمات القرآن: روابط التلاوات والنصوص والتفسير والبحث."""
from __future__ import annotations

import time
from functools import lru_cache

from bot.content.surahs import SURAH_BY_NUMBER, SurahInfo
from bot.services.http import HttpError, get_json

QURAN_COM_API = "https://api.quran.com/api/v4"
ALQURAN_CLOUD_API = "https://api.alquran.cloud/v1"
TAFSIR_CDN = "https://cdn.jsdelivr.net/gh/spa5k/tafsir_api@main/tafsir"
TAFSIR_EDITION = "ar-tafsir-muyassar"

# تطبيع رقم السورة إلى ثلاث خانات لروابط mp3quran
_surah_audio_cache: dict[tuple[int, int], tuple[float, str]] = {}
_CACHE_TTL = 6 * 3600


async def resolve_surah_audio(reciter, surah_number: int) -> str:
    """يرجع رابط صوت السورة الكاملة للقارئ."""
    key = (reciter.id, surah_number)
    cached = _surah_audio_cache.get(key)
    if cached and time.time() - cached[0] < _CACHE_TTL:
        return cached[1]

    if reciter.source == "mp3quran" or "{" in (reciter.edition or ""):
        url = reciter.edition.format(surah=surah_number)
    elif reciter.source == "quran_com":
        data = await get_json(f"{QURAN_COM_API}/chapter_recitations/{reciter.edition}/{surah_number}")
        url = data["audio_file"]["audio_url"]
    else:  # alquran_cloud
        data = await get_json(f"{ALQURAN_CLOUD_API}/surah/{surah_number}/{reciter.edition}")
        payload = data.get("data") or {}
        url = payload.get("audio")
        if not url:
            ayahs = payload.get("ayahs") or []
            url = ayahs[0].get("audio") if ayahs else None
        if not url:
            raise HttpError("لا تتوفر تلاوة صوتية لهذه السورة عند هذا القارئ.")
    _surah_audio_cache[key] = (time.time(), url)
    return url


async def get_surah_verses(surah_number: int) -> list[dict]:
    """نص المصحف برواية حفص (رسم عثماني) مع أرقام الآيات."""
    data = await get_json(
        f"{QURAN_COM_API}/quran/verses/uthmani", params={"chapter_number": surah_number}
    )
    out = []
    for v in data.get("verses", []):
        out.append({
            "key": v.get("verse_key", f"{surah_number}:0"),
            "number": int(str(v.get("verse_key", "0:0")).split(":")[-1]),
            "text": v.get("text_uthmani", ""),
        })
    return out


async def get_page_verses(page_number: int) -> list[dict]:
    """آيات صفحة من مصحف المدينة (1..604)."""
    data = await get_json(QURAN_COM_API + "/quran/verses/uthmani", params={"page_number": page_number})
    out = []
    for v in data.get("verses", []):
        key = v.get("verse_key", "0:0")
        surah_no, ayah_no = key.split(":")
        out.append({
            "key": key,
            "surah": int(surah_no),
            "surah_name": SURAH_BY_NUMBER.get(int(surah_no)).name if SURAH_BY_NUMBER.get(int(surah_no)) else "",
            "ayah": int(ayah_no),
            "text": v.get("text_uthmani", ""),
        })
    return out


async def get_tafsir(surah_number: int, ayah_number: int) -> str | None:
    """تفسير الميسر للآية من مصدر موثوق."""
    try:
        data = await get_json(f"{TAFSIR_CDN}/{TAFSIR_EDITION}/{surah_number}/{ayah_number}.json")
    except HttpError:
        return None
    text = (data.get("text") or "").strip()
    return text or None


async def search_quran(query: str, size: int = 8) -> list[dict]:
    """بحث في نصوص القرآن (رسم عثماني) عبر AlQuran Cloud."""
    from urllib.parse import quote

    data = await get_json(f"{ALQURAN_CLOUD_API}/search/{quote(query)}/all/quran-uthmani")
    if data.get("code") != 200:
        raise HttpError("تعذّر البحث في المصحف حاليًا. حاول بعد قليل.")
    results = []
    for r in (data.get("data") or {}).get("matches") or []:
        surah_no = (r.get("surah") or {}).get("number")
        ayah_no = r.get("numberInSurah")
        if not surah_no or not ayah_no:
            continue
        text = (r.get("text") or "").lstrip("﻿")
        results.append({
            "key": f"{surah_no}:{ayah_no}",
            "text": text,
            "highlighted": text,
        })
        if len(results) >= size:
            break
    return results


async def get_ayah(surah_number: int, ayah_number: int) -> dict | None:
    data = await get_json(f"{ALQURAN_CLOUD_API}/ayah/{surah_number}:{ayah_number}/quran-uthmani")
    if data.get("code") != 200:
        return None
    verse = data.get("data") or {}
    text = (verse.get("text") or "").lstrip("﻿")
    if not text:
        return None
    return {"key": f"{surah_number}:{ayah_number}", "text": text}


def surah_info(number: int) -> SurahInfo | None:
    return SURAH_BY_NUMBER.get(number)


def validate_surah(number: int) -> bool:
    return number in SURAH_BY_NUMBER


async def get_translation(surah_number: int, ayah_number: int, edition: str = "en.sahih") -> dict | None:
    """ترجمة معاني آية (افتراضيًا Sahih International بالإنجليزية) عبر AlQuran Cloud."""
    data = await get_json(f"{ALQURAN_CLOUD_API}/ayah/{surah_number}:{ayah_number}/{edition}")
    if data.get("code") != 200:
        return None
    verse = data.get("data") or {}
    text = (verse.get("text") or "").strip()
    if not text:
        return None
    return {
        "key": f"{surah_number}:{ayah_number}",
        "text": text,
        "edition": (verse.get("edition") or {}).get("englishName", edition),
    }
