"""اختبارات استيراد أحاديث الكتب التسعة من الملفات المحلية."""
from __future__ import annotations

import json

from sqlalchemy import func, select

from bot.database.models import Hadith
from bot.services.hadith_import import KUTUB_TISAA, clean_arabic, import_kutub_tisaa


async def test_clean_arabic_strips_invisible_marks_and_spaces():
    assert clean_arabic("  حَدِيثٌ‏\n  ثَانٍ  ") == "حَدِيثٌ ثَانٍ"
    assert clean_arabic(None) == ""
    assert clean_arabic("   ") == ""


async def test_import_kutub_tisaa_adds_missing_and_is_idempotent(session, tmp_path):
    for item in KUTUB_TISAA:
        entries = []
        if item["key"] == "bukhari":
            entries = [
                {"idInBook": 1, "arabic": " حَدِيثُ الْبُخَارِيِّ الْأَوَّلُ‏ "},
                {"idInBook": 2, "arabic": "   "},  # فارغ — يُتجاهَل
            ]
        elif item["key"] == "malik":
            entries = [{"idInBook": 7, "arabic": "حديث مالك السابع"}]
        else:
            entries = [{"idInBook": 1, "arabic": f"حديث كتاب {item['book']}"}]
        (tmp_path / f"{item['key']}.json").write_text(
            json.dumps({"metadata": {}, "hadiths": entries}, ensure_ascii=False),
            encoding="utf-8",
        )

    stats = await import_kutub_tisaa(session, data_dir=tmp_path, download=False)
    total_expected = len(KUTUB_TISAA)  # حديث واحد من كل كتاب (الثاني في البخاري فارغ)
    assert stats["added"] == total_expected
    assert stats["skipped_empty"] == 1
    assert stats["books"]["صحيح البخاري"] == 1
    assert stats["books"]["سنن الدارمي"] == 1

    first = (
        await session.execute(
            select(Hadith).where(Hadith.book == "صحيح البخاري", Hadith.number == "1")
        )
    ).scalar_one()
    assert first.text == "حَدِيثُ الْبُخَارِيِّ الْأَوَّلُ"
    assert first.grade == "صحيح"
    assert first.source == "صحيح البخاري (1)"
    malik = (
        await session.execute(
            select(Hadith).where(Hadith.book == "موطأ الإمام مالك", Hadith.number == "7")
        )
    ).scalar_one()
    assert malik.grade is None
    assert malik.source == "موطأ الإمام مالك (7)"

    count_before = (await session.execute(select(func.count(Hadith.id)))).scalar_one()
    stats2 = await import_kutub_tisaa(session, data_dir=tmp_path, download=False)
    assert stats2["added"] == 0
    assert stats2["skipped_existing"] == total_expected
    count_after = (await session.execute(select(func.count(Hadith.id)))).scalar_one()
    assert count_after == count_before
