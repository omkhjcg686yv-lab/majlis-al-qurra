from bot.content.seed_adhkar import ADHKAR, DHIKR_CATEGORIES
from bot.content.seed_hadith import HADITH_BOOKS, HADITHS
from bot.content.seed_reciters import RECITERS
from bot.content.surahs import (
    JUZ_STARTS,
    SURAH_BY_NUMBER,
    SURAHS,
    TOTAL_AYAHS,
    TOTAL_PAGES,
    juz_of,
    search_surahs,
)


def test_surahs_integrity():
    assert len(SURAHS) == 114
    assert [s.number for s in SURAHS] == list(range(1, 115))
    assert sum(s.ayahs for s in SURAHS) == 6236
    assert TOTAL_AYAHS == 6236
    assert TOTAL_PAGES == 604
    assert SURAH_BY_NUMBER[1].name == "الفاتحة"
    assert SURAH_BY_NUMBER[1].ayahs == 7
    assert SURAH_BY_NUMBER[2].name == "البقرة"
    assert SURAH_BY_NUMBER[2].ayahs == 286
    assert SURAH_BY_NUMBER[114].name == "الناس"


def test_juz_starts_and_lookup():
    assert len(JUZ_STARTS) == 30
    assert juz_of(1, 1) == 1
    assert juz_of(2, 142) == 2
    assert juz_of(2, 141) == 1
    assert juz_of(114, 1) == 30


def test_search_surahs():
    assert search_surahs("البقرة")[0].number == 2
    assert search_surahs("2")[0].number == 2
    assert search_surahs("سورة الكهف")[0].number == 18
    assert search_surahs("سورة غير موجودة") == []


def test_adhkar_seed_integrity():
    assert len(DHIKR_CATEGORIES) == 17
    keys = {c["key"] for c in DHIKR_CATEGORIES}
    assert len(keys) == 17
    assert len(ADHKAR) >= 40
    for key, text, source, repeat_count, explanation in ADHKAR:
        assert key in keys, f"unknown category {key}"
        assert len(text) > 10
        assert source, "every dhikr must cite a source"
        assert isinstance(repeat_count, int) and repeat_count >= 1


def test_hadith_seed_integrity():
    assert len(HADITH_BOOKS) == 11
    assert {"مسند الإمام أحمد", "سنن الدارمي"} <= set(HADITH_BOOKS)
    assert len(HADITHS) >= 300
    for h in HADITHS:
        assert h["book"] in HADITH_BOOKS
        assert h["text"]
        assert h["source"]
        assert h.get("number")
        if h["book"] not in ("الأربعين النووية", "الأحاديث القدسية"):
            assert h["grade"]


def test_reciters_seed_integrity():
    assert len(RECITERS) >= 16
    slugs = [r["slug"] for r in RECITERS]
    assert len(slugs) == len(set(slugs))
    sources = {"quran_com", "alquran_cloud", "mp3quran"}
    names = [r["name_ar"] for r in RECITERS]
    for required in ["عبد الباسط", "المنشاوي", "الحصري", "مصطفى إسماعيل", "العفاسي"]:
        assert any(required in n for n in names), f"missing reciter {required}"
    minshawi_slugs = {r["slug"] for r in RECITERS if r["slug"].startswith("minshawi")}
    assert {"minshawi", "minshawi_mujawwad", "minshawi_muallim", "minshawi_1387"} <= minshawi_slugs
    banna_slugs = {r["slug"] for r in RECITERS if r["slug"].startswith("banna")}
    assert {"banna", "banna_mujawwad"} <= banna_slugs
    for slug in ("banna", "banna_mujawwad"):
        b = next(r for r in RECITERS if r["slug"] == slug)
        assert "mahmoud-banna" in b["edition"] and b["source"] == "mp3quran"
    classic = {"muhammad_refaat", "tablawi", "tablawi_mujawwad", "muhammad_jibreel",
               "muhammad_abdulkareem", "muhammad_abdulkareem_warsh", "ali_hudhaifi",
               "ali_hudhaifi_qalun", "ali_hudhaifi_shuba", "abdullah_khayyat", "ali_jaber",
               "abdulbari_muhammad", "mustafa_lahouni", "ahmad_amer", "ali_souissi",
               "abdulrasheed_sufi_khalaf", "abdulrasheed_sufi_susi", "abdulrasheed_sufi_hafs",
               "mahmoud_sheimy", "muhammad_shareef", "muhammad_khalil", "imad_hafez",
               "abdulwadood_haneef", "ahmad_masarawi", "saber_abdulhakam_1",
               "zain_ahmad", "sayed_ramadan", "shaban_sayyad", "husayni_azazi",
               "abdulbasit_warsh", "muhammad_ayyoub_mumayyaz"}
    assert classic <= {r["slug"] for r in RECITERS}
    for slug in ("muhammad_refaat", "tablawi", "muhammad_jibreel", "ali_hudhaifi"):
        b = next(r for r in RECITERS if r["slug"] == slug)
        assert b["source"] == "mp3quran" and "{surah" in b["edition"]
    for r in RECITERS:
        assert r["source"] in sources
        assert r["edition"]
        if r["source"] == "mp3quran":
            assert "{surah" in r["edition"]
