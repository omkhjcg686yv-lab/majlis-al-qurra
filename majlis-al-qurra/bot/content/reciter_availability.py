"""السور المتاحة للقراء الذين لا يملكون مصحفًا كاملًا (114 سورة) في المصدر."""
from __future__ import annotations

from bot.content.seed_reciters_catalog import CATALOG_PARTIAL_SURAHS

PARTIAL_SURAH_LISTS: dict[str, str] = {
    "muhammad_refaat": "1,10,11,12,17,18,19,20,48,54,55,56,69,72,73,75,76,77,78,79,81,82,83,85,86,87,88,89,96,98,100",
    "abdulbari_muhammad_muallim": "1,3,5,27,28,29,30,31,32,33,34,35,36,37,38,39,40,41,42,43,44,45,46,47,48,49,50,51,52,53,54,55,56,57,58,59,60,61,62,63,64,65,66,67,68,69,70,71,72,73,74,75,76,77,78,79,80,81,82,83,84,85,86,87,88,89,90,91,92,93,94,95,96,97,98,99,100,101,102,103,104,105,106,107,108,109,110,111,112,113,114",
    "ahmad_masarawi_yaqoub": "51,52,53,54,55,56,57,58,59,60,61,62,63,64,65,66,67,68,69,70,71,72,73,74,75,76,77,78,79,80,81,82,83,84,85,86,87,88,89,90,91,92,93,94,95,96,97,98,99,100,101,102,103,104,105,106,107,108,109,110,111,112,113,114",
    "shaban_sayyad": "2,3,4,5,6,7,9,10,11,12,13,16,17,19,20,21,22,24,26,27,28,29,32,33,35,38,40,41,42,43,45,46,47,52,53,54,59,60,67,68,69,77,78,79,80,81,82,87,88,89,90,91,92,94,95,96,97,98,99,100,101,102,103,104,105",
    "husayni_azazi": "58,59,60,61,62,63,64,65,66,67,68,69,70,71,72,73,74,75,76,77,78,79,80,81,82,83,84,85,86,87,88,89,90,91,92,93,94,95,96,97,98,99,100,101,102,103,104,105,106,107,108,109,110,111,112,113,114",
}
PARTIAL_RECITER_SURAHS: dict[str, frozenset[int]] = {
    slug: frozenset(int(x) for x in values.split(","))
    for slug, values in PARTIAL_SURAH_LISTS.items()
}
# نسخ فهرس mp3quran التي لا تملك 114 سورة
CATALOG_RECITER_SURAHS: dict[str, frozenset[int]] = {
    slug: frozenset(int(x) for x in values.split(",") if x.strip())
    for slug, values in CATALOG_PARTIAL_SURAHS.items()
}
ALL_SURAH_NUMBERS: tuple[int, ...] = tuple(range(1, 115))


def available_surahs(slug: str) -> tuple[int, ...]:
    """أرقام السور المتاحة للقارئ مرتبة؛ للقراء الكاملين 1..114."""
    partial = PARTIAL_RECITER_SURAHS.get(slug) or CATALOG_RECITER_SURAHS.get(slug)
    if partial is None:
        return ALL_SURAH_NUMBERS
    return tuple(sorted(partial))


def surah_count(slug: str) -> int:
    return len(available_surahs(slug))


def is_surah_available(slug: str, surah_number: int) -> bool:
    partial = PARTIAL_RECITER_SURAHS.get(slug) or CATALOG_RECITER_SURAHS.get(slug)
    if partial is None:
        return 1 <= surah_number <= 114
    return surah_number in partial
