"""زرع المحتوى الأولي الثابت (أذكار، أحاديث، قراء) — عملية idempotent."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.seed_adhkar import ADHKAR, DHIKR_CATEGORIES
from bot.content.seed_books import BOOKS
from bot.content.seed_hadith import HADITHS
from bot.content.seed_haram import HARAM_VIDEOS
from bot.content.seed_reciters import RECITERS
from bot.content.seed_reciters_catalog import CATALOG_RECITERS
from bot.database.models import Book, Dhikr, DhikrCategory, Hadith, HaramMedia, Reciter


async def seed_all(session: AsyncSession) -> dict[str, int]:
    counts = {"categories": 0, "adhkar": 0, "hadiths": 0, "reciters": 0, "haram": 0, "books": 0}

    existing_categories = (await session.execute(select(func.count(DhikrCategory.id)))).scalar_one()
    if existing_categories == 0:
        cat_by_key: dict[str, DhikrCategory] = {}
        for i, item in enumerate(DHIKR_CATEGORIES):
            cat = DhikrCategory(
                key=item["key"],
                title=item["title"],
                icon=item.get("icon", "🌙"),
                description=item.get("description"),
                sort_order=item.get("sort_order", i + 1),
            )
            session.add(cat)
            cat_by_key[item["key"]] = cat
        await session.flush()
        for i, (key, text, source, repeat, explanation) in enumerate(ADHKAR):
            cat = cat_by_key.get(key)
            if not cat:
                continue
            session.add(
                Dhikr(
                    category_id=cat.id,
                    text=text,
                    source=source,
                    repeat_count=repeat,
                    explanation=explanation,
                    sort_order=i + 1,
                )
            )
            counts["adhkar"] += 1
        counts["categories"] = len(DHIKR_CATEGORIES)

    existing_hadith_keys = {
        (row.book, row.number)
        for row in (await session.execute(select(Hadith.book, Hadith.number))).all()
    }
    for h in HADITHS:
        key = (h["book"], h["number"])
        if key in existing_hadith_keys:
            continue
        session.add(Hadith(**h))
        existing_hadith_keys.add(key)
        counts["hadiths"] += 1

    existing_reciters = {
        r.slug: r for r in (await session.execute(select(Reciter))).scalars().all()
    }
    for r in RECITERS:
        rec = existing_reciters.get(r["slug"])
        if rec is None:
            session.add(Reciter(**r))
            counts["reciters"] += 1
        elif r["slug"] in ("minshawi", "mustafa_ismail", "husary", "husary_muallim") and (
            rec.source != r["source"] or rec.edition != r["edition"]
        ):
            # ترقية القراء إلى مصدر mp3quran (تلاوات كاملة 114 سورة لكل نسخة)
            for field, value in r.items():
                if field != "slug":
                    setattr(rec, field, value)

    # فهرس mp3quran الكامل: يُضاف كل قارئ وكل نسخة لم تكن موجودة.
    # نمنع التكرار بالرابط (edition) لأن بعض النسخ المنسّقة تستخدم نفس خادم الصوت.
    all_reciters = (await session.execute(select(Reciter))).scalars().all()
    existing_editions = {r.edition: r for r in all_reciters}
    existing_slugs = {r.slug for r in all_reciters}
    for item in CATALOG_RECITERS:
        if item["slug"] in existing_slugs or item["edition"] in existing_editions:
            continue
        row = Reciter(**item)
        session.add(row)
        existing_slugs.add(item["slug"])
        existing_editions[item["edition"]] = row
        counts["reciters"] += 1

    existing_haram = {
        row.url: row
        for row in (await session.execute(select(HaramMedia))).scalars().all()
    }
    for i, item in enumerate(HARAM_VIDEOS, 1):
        thumb = item.get("thumb")
        existing = existing_haram.get(item["url"])
        if existing is not None:
            # تعبئة الصورة المصغّرة للعناصر المضافة سابقًا دون إنشاء تكرار
            if thumb and existing.thumbnail_url != thumb:
                existing.thumbnail_url = thumb
            continue
        row = HaramMedia(
            title=item["title"],
            kind="video",
            url=item["url"],
            description=item["description"],
            thumbnail_url=thumb,
            sort_order=i,
        )
        session.add(row)
        existing_haram[row.url] = row
        counts["haram"] += 1

    # مكتبة الكتب والمواد: لا تُكرَّر بحسب (العنوان، المؤلف)
    existing_books = {
        (row.title, row.author or "")
        for row in (await session.execute(select(Book))).scalars().all()
    }
    for item in BOOKS:
        key = (item["title"], item.get("author", ""))
        if key in existing_books:
            continue
        session.add(Book(**item))
        existing_books.add(key)
        counts["books"] += 1

    await session.commit()
    return counts
