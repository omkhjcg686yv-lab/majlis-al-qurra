"""اختبارات زرع مكتبة الكتب: التغطية، صحة البيانات، وعدم التكرار."""
from __future__ import annotations

from collections import Counter

from sqlalchemy import select

from bot.content.seed_books import BOOKS
from bot.database.models import Book
from bot.handlers.library import LIBRARY_CATEGORIES
from bot.services.seed_service import seed_all


def test_books_cover_every_library_category():
    counts = Counter(item["category"] for item in BOOKS)
    missing = [cat for cat in LIBRARY_CATEGORIES if counts.get(cat, 0) == 0]
    assert not missing, f"أقسام بلا كتب: {missing}"
    assert len(BOOKS) >= 30


def test_every_book_is_complete_and_verifiable():
    for item in BOOKS:
        assert item["title"].strip()
        assert item["author"].strip()
        assert item["category"] in LIBRARY_CATEGORIES, item["title"]
        assert item.get("content") or item.get("file_url"), item["title"]
        if item.get("file_url"):
            assert item["file_url"].startswith("https://"), item["title"]
            assert " " not in item["file_url"], item["title"]
        if item.get("description"):
            assert len(item["description"]) >= 40, item["title"]


def test_book_titles_and_authors_are_unique():
    keys = [(item["title"], item["author"]) for item in BOOKS]
    assert len(keys) == len(set(keys))


def test_books_with_readable_content_are_short_works():
    with_content = [item for item in BOOKS if item.get("content")]
    assert with_content, "يجب أن يوجد كتاب واحد على الأقل بنص كامل"
    for item in with_content:
        assert len(item["content"]) > 500, item["title"]
        assert len(item["content"]) < 40000, item["title"]


async def test_seed_fills_books_and_is_idempotent(session, session_factory):
    first = await seed_all(session)
    assert first["books"] == len(BOOKS)

    async with session_factory() as s:
        rows = (await s.execute(select(Book))).scalars().all()
    assert len(rows) == len(BOOKS)
    assert {row.category for row in rows} == set(LIBRARY_CATEGORIES)
    assert any(row.content for row in rows)

    async with session_factory() as s:
        second = await seed_all(s)
        assert second["books"] == 0
        count = len((await s.execute(select(Book))).scalars().all())
    assert count == len(BOOKS)
