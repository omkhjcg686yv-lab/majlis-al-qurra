"""استيراد جامع الكتب التسعة (نصوص عربية) إلى جدول الأحاديث — عملية idempotent.

المصدر: مستودع AhmedBaset/hadith-json (tag v1.2.0) المستخرج من sunnah.com.
تُحفظ ملفات المصدر مؤقتًا في data/hadith_src/ لتجنب إعادة التنزيل عند التحديث.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Hadith

DATA_VERSION = "v1.2.0"
BASE_URL = (
    f"https://raw.githubusercontent.com/AhmedBaset/hadith-json/{DATA_VERSION}"
    "/db/by_book/the_9_books"
)

# (مفتاح الملف في المستودع، اسم الكتاب في تطبيقنا، اسم المصدر، الدرجة إن كانت لازمة)
KUTUB_TISAA: list[dict] = [
    {"key": "bukhari", "book": "صحيح البخاري", "source": "صحيح البخاري", "grade": "صحيح"},
    {"key": "muslim", "book": "صحيح مسلم", "source": "صحيح مسلم", "grade": "صحيح"},
    {"key": "abudawud", "book": "سنن أبي داود", "source": "سنن أبي داود", "grade": None},
    {"key": "tirmidhi", "book": "جامع الترمذي", "source": "جامع الترمذي", "grade": None},
    {"key": "nasai", "book": "سنن النسائي", "source": "سنن النسائي", "grade": None},
    {"key": "ibnmajah", "book": "سنن ابن ماجه", "source": "سنن ابن ماجه", "grade": None},
    {"key": "malik", "book": "موطأ الإمام مالك", "source": "موطأ الإمام مالك", "grade": None},
    {"key": "ahmed", "book": "مسند الإمام أحمد", "source": "مسند الإمام أحمد", "grade": None},
    {"key": "darimi", "book": "سنن الدارمي", "source": "سنن الدارمي", "grade": None},
]

_INVISIBLE_RE = re.compile(r"[‎‏‪-‮⁦-⁩]")
_SPACE_RE = re.compile(r"\s+")


def clean_arabic(text: str | None) -> str:
    if not text:
        return ""
    text = _INVISIBLE_RE.sub("", text)
    return _SPACE_RE.sub(" ", text).strip()


def default_data_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "hadith_src"


async def download_dataset(data_dir: Path | None = None, timeout: float = 300.0) -> Path:
    """تنزيل ملفات الكتب التسعة إن لم تكن موجودة محليًا."""
    data_dir = data_dir or default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
        for item in KUTUB_TISAA:
            path = data_dir / f"{item['key']}.json"
            if path.exists() and path.stat().st_size > 1000:
                continue
            url = f"{BASE_URL}/{item['key']}.json"
            tmp = path.with_suffix(".json.part")
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                with tmp.open("wb") as f:
                    async for chunk in resp.aiter_bytes(1024 * 64):
                        f.write(chunk)
            tmp.replace(path)
    return data_dir


async def import_kutub_tisaa(
    session: AsyncSession,
    data_dir: Path | None = None,
    download: bool = True,
    batch_size: int = 500,
) -> dict:
    """إدخال جميع أحاديث الكتب التسعة الناقصة. لا يحذف أو يكرر الموجود."""
    data_dir = data_dir or default_data_dir()
    if download:
        await download_dataset(data_dir)
    existing_keys = {
        (book, number)
        for book, number in (
            await session.execute(select(Hadith.book, Hadith.number))
        ).all()
    }
    stats = {"added": 0, "skipped_existing": 0, "skipped_empty": 0, "books": {}}
    pending: list[dict] = []

    async def flush() -> None:
        # كل دفعة تُثبَّت فورًا: معاملات قصيرة لا تحجب كتابات البوت، والاستيراد
        # يستأنف من حيث توقّف إن انقطع في منتصفه.
        nonlocal pending
        if pending:
            await session.execute(insert(Hadith), pending)
            await session.commit()
            pending = []

    for item in KUTUB_TISAA:
        path = data_dir / f"{item['key']}.json"
        if not path.exists():
            raise FileNotFoundError(f"ملف المصدر غير موجود: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        added_here = 0
        for h in payload.get("hadiths", []):
            number = str(h.get("idInBook") or "").strip()
            text = clean_arabic(h.get("arabic"))
            if not number or not text:
                stats["skipped_empty"] += 1
                continue
            key = (item["book"], number)
            if key in existing_keys:
                stats["skipped_existing"] += 1
                continue
            pending.append(
                {
                    "book": item["book"],
                    "number": number,
                    "text": text,
                    "narrator": None,
                    "source": f"{item['source']} ({number})",
                    "grade": item["grade"],
                    "explanation": None,
                    "is_active": True,
                }
            )
            existing_keys.add(key)
            added_here += 1
            stats["added"] += 1
            if len(pending) >= batch_size:
                await flush()
        stats["books"][item["book"]] = added_here
    await flush()
    await session.commit()
    return stats
