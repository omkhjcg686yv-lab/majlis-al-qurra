"""البحث في الأحاديث يجب أن يجد النص المشكَّل بكلمة غير مشكَّلة."""
from __future__ import annotations

from sqlalchemy import or_, select

from bot.database.models import Hadith
from bot.services.arabic_search import normalize_arabic, normalized_column


def test_normalize_removes_diacritics_and_unifies_alef():
    assert normalize_arabic("الصَّلَاةُ") == "الصلاة"
    assert normalize_arabic("أَحْمَد") == "احمد"
    assert normalize_arabic("إِسْحَاق") == "اسحاق"


async def test_search_matches_diacritized_text(session):
    session.add_all([
        Hadith(book="صحيح البخاري", number="1", text="حَدَّثَنَا عَبْدُ اللَّهِ بْنُ يُوسُفَ عَنِ الصَّلَاةِ", source="صحيح البخاري (1)"),
        Hadith(book="صحيح مسلم", number="2", text="عَنْ أَبِي هُرَيْرَةَ فِي الزَّكَاةِ", source="صحيح مسلم (2)"),
    ])
    await session.commit()

    needle = normalize_arabic("الصلاة")
    rows = (
        await session.execute(
            select(Hadith).where(
                Hadith.is_active.is_(True),
                or_(
                    normalized_column(Hadith.text).like(f"%{needle}%"),
                    normalized_column(Hadith.narrator).like(f"%{needle}%"),
                    normalized_column(Hadith.book).like(f"%{needle}%"),
                ),
            ).order_by(Hadith.id).limit(10)
        )
    ).scalars().all()
    assert len(rows) == 1
    assert "الصَّلَاةِ" in rows[0].text

    needle2 = normalize_arabic("الزَّكَاةِ")
    rows2 = (
        await session.execute(
            select(Hadith).where(normalized_column(Hadith.text).like(f"%{needle2}%")).limit(10)
        )
    ).scalars().all()
    assert len(rows2) == 1
