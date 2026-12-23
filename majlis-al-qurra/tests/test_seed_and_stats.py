from collections import Counter

from sqlalchemy import func, select

from bot.content.seed_books import BOOKS
from bot.content.seed_haram import HARAM_VIDEOS
from bot.content.seed_reciters import RECITERS as CURATED_RECITERS
from bot.content.seed_reciters_catalog import CATALOG_RECITERS
from bot.content.seed_hadith import HADITH_BOOKS, HADITHS
from bot.database.models import Book, Dhikr, DhikrCategory, Hadith, HaramMedia, Reciter
from bot.services.seed_service import seed_all
from bot.services.stats_service import count_users, events_summary, record_event


# الفهرس يضيف النسخ التي لم يكن صوتها موجودًا في القائمة المنسّقة
_CURATED_EDITIONS = {r["edition"] for r in CURATED_RECITERS}
EXPECTED_RECITERS = len(CURATED_RECITERS) + len(
    [c for c in CATALOG_RECITERS if c["edition"] not in _CURATED_EDITIONS]
)


async def test_seed_is_idempotent(session):
    first = await seed_all(session)
    assert first == {"categories": 17, "adhkar": 44, "hadiths": 303, "reciters": EXPECTED_RECITERS, "haram": len(HARAM_VIDEOS), "books": len(BOOKS)}
    second = await seed_all(session)
    assert second == {"categories": 0, "adhkar": 0, "hadiths": 0, "reciters": 0, "haram": 0, "books": 0}
    for model, expected in [(DhikrCategory, 17), (Dhikr, 44), (Hadith, 303), (Reciter, EXPECTED_RECITERS), (HaramMedia, len(HARAM_VIDEOS)), (Book, len(BOOKS))]:
        count = (await session.execute(select(func.count(model.id)))).scalar_one()
        assert count == expected
    by_book = Counter(h["book"] for h in HADITHS)
    assert set(by_book) <= set(HADITH_BOOKS)
    assert all(by_book[b] > 0 for b in by_book)


async def test_stats_service(session, user):
    await record_event(session, user.id, "section_open", "quran")
    await record_event(session, user.id, "listen", "مشاري العفاسي")
    await record_event(session, user.id, "listen", "مشاري العفاسي")
    await session.commit()
    counts = await count_users(session)
    assert counts["total"] == 1
    assert counts["new_today"] == 1
    assert counts["banned"] == 0
    summary = await events_summary(session, days=7)
    assert summary["total_events"] == 3
    assert summary["active_users"] == 1
    assert summary["top_reciters"][0] == ("مشاري العفاسي", 2)
