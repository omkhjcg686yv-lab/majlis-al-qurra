"""فهرس القراء الواسع من mp3quran: شكل البيانات، الروايات، السور الجزئية، والزرع."""
from __future__ import annotations

import re

from sqlalchemy import func, select

from bot.content.reciter_availability import available_surahs, is_surah_available, surah_count
from bot.content.seed_reciters import RECITERS as CURATED_RECITERS
from bot.content.seed_reciters_catalog import CATALOG_PARTIAL_SURAHS, CATALOG_RECITERS
from bot.database.models import Reciter
from bot.services.seed_service import seed_all

# النسخ المنسّقة يدويًا تبقى كما هي، ويُضاف من الفهرس كل نسخة لم يكن صوتها موجودًا.
CURATED_EDITIONS = {r["edition"] for r in CURATED_RECITERS}
CATALOG_NEW = [c for c in CATALOG_RECITERS if c["edition"] not in CURATED_EDITIONS]
EXPECTED_RECITERS = len(CURATED_RECITERS) + len(CATALOG_NEW)

REWAYAT = [
    "حفص عن عاصم",
    "ورش عن نافع",
    "قالون عن نافع",
    "الدوري عن أبي عمرو",
    "الدوري عن الكسائي",
    "شعبة",
    "خلف عن حمزة",
    "البزي عن ابن كثير",
    "قنبل عن ابن كثير",
    "السوسي عن أبي عمرو",
    "يعقوب",
    "ابن ذكوان",
    "هشام عن ابن عامر",
    "ابن جماز",
    "الأزرق",
    "الأصبهاني",
    "أبي نشيط",
]


def test_catalog_shape():
    assert len(CATALOG_RECITERS) == 302
    slugs = [r["slug"] for r in CATALOG_RECITERS]
    editions = [r["edition"] for r in CATALOG_RECITERS]
    assert len(set(slugs)) == len(slugs)
    assert len(set(editions)) == len(editions)
    for r in CATALOG_RECITERS:
        assert re.fullmatch(r"mq\d+-\d+", r["slug"]), r
        assert r["name_ar"].strip()
        assert r["source"] == "mp3quran"
        assert r["audio_mode"] == "surah"
        assert r["style"] in {"murattal", "mujawwad"}
        assert r["riwaya"].strip()
        assert r["edition"].startswith("https://")
        assert "{surah:03d}" in r["edition"]
        assert isinstance(r["sort_order"], int)


def test_catalog_covers_every_riwaya_in_the_source():
    labels = {r["riwaya"] for r in CATALOG_RECITERS}
    assert len(labels) == 30
    for rewaya in REWAYAT:
        assert any(rewaya in label for label in labels), rewaya
    hafs = [r for r in CATALOG_RECITERS if "حفص" in r["riwaya"]]
    assert len(hafs) > 200


def test_minshawi_has_four_copies_all_hafs():
    minshawi = [r for r in CATALOG_RECITERS if "المنشاوي" in r["name_ar"]]
    assert len(minshawi) == 4
    assert all("حفص" in r["riwaya"] for r in minshawi)
    assert all(r["name_ar"] == "محمد صديق المنشاوي" for r in minshawi)


def test_partial_surah_lists_are_valid():
    slugs = {r["slug"] for r in CATALOG_RECITERS}
    assert set(CATALOG_PARTIAL_SURAHS) <= slugs
    assert len(CATALOG_PARTIAL_SURAHS) == 87
    for slug, values in CATALOG_PARTIAL_SURAHS.items():
        numbers = [int(x) for x in values.split(",") if x.strip()]
        assert numbers, slug
        assert len(set(numbers)) == len(numbers)
        assert all(1 <= n <= 114 for n in numbers)
        assert available_surahs(slug) == tuple(sorted(numbers))
        assert surah_count(slug) == len(numbers)
        assert is_surah_available(slug, numbers[0])
    full = next(r["slug"] for r in CATALOG_RECITERS if r["slug"] not in CATALOG_PARTIAL_SURAHS)
    assert surah_count(full) == 114
    assert not is_surah_available(full, 0)


async def test_seed_includes_the_full_catalog(session):
    first = await seed_all(session)
    assert first["reciters"] == EXPECTED_RECITERS
    assert (await session.execute(select(func.count(Reciter.id)))).scalar_one() == EXPECTED_RECITERS
    distinct_names = (
        await session.execute(select(func.count(func.distinct(Reciter.name_ar))))
    ).scalar_one()
    expected_names = {r["name_ar"] for r in CURATED_RECITERS} | {c["name_ar"] for c in CATALOG_NEW}
    assert distinct_names == len(expected_names)
    stored_editions = set((await session.execute(select(Reciter.edition))).scalars().all())
    for r in CATALOG_RECITERS:
        assert r["edition"] in stored_editions
    # لا نسخ مكرّرة بنفس رابط الصوت
    editions = (await session.execute(select(Reciter.edition))).scalars().all()
    assert len(editions) == len(set(editions))
    second = await seed_all(session)
    assert second["reciters"] == 0
