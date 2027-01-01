#!/usr/bin/env python3
"""يستورد امتحانات الويب (exams-index.json) إلى مكتبة الامتحانات في البوت.

الاستخدام على السيرفر (نفس قاعدة البيانات الحقيقية):
    python scripts/import_web_exams.py --dry-run      # معاينة بلا كتابة
    python scripts/import_web_exams.py                # تنفيذ فعلي

آمن للتكرار: يُعرَّف الامتحان بـ slug، فالموجود بيتحدّث والناقص بيتضاف،
**ولا يُحذف أي امتحان** (بما فيهم امتحانات المالك القديمة).

قواعد الخريطة (متفق عليها):
• scope_label = level + « · الفصل <الترتيب>» لو فيه chapter_no ومفيش رقم فصل في النص.
• scope = term لو النص فيه «الترم» · chapter لو فيه chapter_no · وإلا full.
• difficulty: «متقدم» → hard · «متوسط» → medium · غير كده (أو level فاضي) → medium.
• لا يُخترع رقم فصل: الامتحان اللي بلا chapter_no بياخد scope=full بلا رقم.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

DEFAULT_INDEX = "https://omkhjcg686yv-lab.github.io/majlis-exam-50/exams-index.json"

# السكربت بيتشغّل من جذر الريبو، والحزمة جوه majlis-al-qurra/ — نظبط المسار بنفسه
_HERE = Path(__file__).resolve().parent
for _candidate in (_HERE.parent, _HERE.parent / "majlis-al-qurra"):
    if (_candidate / "bot").is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

# المواد المقبولة في المكتبة (نفس مفاتيح exam_library.SUBJECTS)
SUBJECTS = {
    "arabic",
    "english",
    "math",
    "history",
    "physics",
    "chemistry",
    "biology",
    "science",
    "programming",
}

ORDINAL_M = {
    1: "الأول",
    2: "الثاني",
    3: "الثالث",
    4: "الرابع",
    5: "الخامس",
    6: "السادس",
    7: "السابع",
    8: "الثامن",
    9: "التاسع",
    10: "العاشر",
}

# حقول بنكمّلها لو فاضية بس — عشان منضيّعش نص المالك الأكثر تفصيلًا
FILL_ONLY_FIELDS = ("scope_label", "note")

# الحقول التي نُديرها؛ أي تغيّر فيها يعني «تحديث»
OWNED_FIELDS = (
    "subject",
    "title",
    "url",
    "scope",
    "scope_label",
    "difficulty",
    "questions",
    "marks",
    "minutes",
    "question_type",
    "sort_order",
    "note",
    "is_active",
)


def load_index(source: str) -> dict:
    if source.startswith("http://") or source.startswith("https://"):
        request = urllib.request.Request(source, headers={"User-Agent": "MajlisImporter/1.0"})
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - عنوان ثابت
            return json.loads(response.read().decode("utf-8"))
    return json.loads(Path(source).read_text(encoding="utf-8"))


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _difficulty(level: str | None) -> str:
    text = (level or "").strip()
    if "متقدم" in text or "صعب" in text:
        return "hard"
    if "متوسط" in text:
        return "medium"
    if "سهل" in text or "أساسي" in text:
        return "easy"
    return "medium"


def _has_ordinal(text: str, ordinal: int) -> bool:
    word = ORDINAL_M.get(ordinal, "")
    if word and word in text:
        return True
    return str(ordinal) in text.split()


def _scope(level: str | None, chapter_no) -> str:
    if "الترم" in (level or ""):
        return "term"
    if chapter_no:
        return "chapter"
    return "full"


def _scope_label(level: str | None, chapter: str | None, chapter_no) -> str:
    base = (level or "").strip()
    chapter_text = (chapter or "").strip()
    if not base:
        base = chapter_text
    if chapter_no:
        ordinal = _int(chapter_no)
        # نضيف رقم الفصل فقط لو مش موجود في النص أصلًا — مفيش اختراع
        if ordinal and not _has_ordinal(base, ordinal) and not _has_ordinal(chapter_text, ordinal):
            suffix = f"الفصل {ORDINAL_M.get(ordinal, ordinal)}"
            base = f"{base} · {suffix}" if base else suffix
    return base[:160]


def build_row(exam: dict, index_in_subject: int) -> tuple[dict | None, str | None]:
    """يحوّل امتحان ويب إلى صف مكتبة. يرجع (الصف، سبب التخطي)."""
    slug = str(exam.get("slug") or "").strip()
    if not slug:
        return None, "بلا slug"
    subject = str(exam.get("subject") or "").strip()
    if subject not in SUBJECTS:
        return None, f"مادة غير معروفة ({subject or 'فاضية'})"
    title = str(exam.get("title") or "").strip()
    if not title:
        return None, "بلا عنوان"
    url = str(exam.get("url") or "").strip()
    if not url.startswith("http"):
        return None, "بلا رابط"

    level = exam.get("level")
    chapter = exam.get("chapter")
    chapter_no = exam.get("chapter_no")
    ordinal = _int(chapter_no) if chapter_no else 0

    row = {
        "slug": slug[:80],
        "subject": subject,
        "title": title[:200],
        "url": url[:500],
        "scope": _scope(level, chapter_no),
        "scope_label": _scope_label(level, chapter, chapter_no),
        "difficulty": _difficulty(level),
        "questions": _int(exam.get("questions")),
        "marks": _int(exam.get("marks")),
        "minutes": _int(exam.get("minutes")),
        "question_type": "اختيار من متعدد",
        "sort_order": (ordinal or 90) * 10 + index_in_subject,
        "note": (str(chapter).strip()[:255] if chapter else None),
        "is_active": True,
    }
    return row, None


def build_rows(index: dict) -> tuple[list[dict], list[tuple[str, str]]]:
    rows: list[dict] = []
    skipped: list[tuple[str, str]] = []
    seen: set[str] = set()
    for subject_block in index.get("subjects") or []:
        for position, exam in enumerate(subject_block.get("exams") or [], start=1):
            row, reason = build_row(exam, position)
            if row is None:
                skipped.append((str(exam.get("slug") or "?"), reason or "غير معروف"))
                continue
            if row["slug"] in seen:
                skipped.append((row["slug"], "slug مكرر في الملف"))
                continue
            seen.add(row["slug"])
            rows.append(row)
    return rows, skipped


async def run(source: str, dry_run: bool) -> int:
    from sqlalchemy import select

    from bot.database.db import get_session_factory, init_db
    from bot.database.models import Exam

    index = load_index(source)
    rows, skipped = build_rows(index)
    if not rows:
        print("مفيش أي امتحان صالح في الملف — مفيش حاجة اتعملت.")
        return 1

    await init_db()
    factory = get_session_factory()
    added = updated = unchanged = 0
    per_subject: Counter = Counter()

    async with factory() as session:
        existing = {
            exam.slug: exam
            for exam in (await session.execute(select(Exam))).scalars().all()
        }
        for row in rows:
            current = existing.get(row["slug"])
            if current is None:
                added += 1
                per_subject[row["subject"]] += 1
                if not dry_run:
                    session.add(Exam(**row))
                continue
            changes = {}
            for field in OWNED_FIELDS:
                new_value = row[field]
                old_value = getattr(current, field)
                if new_value == old_value:
                    continue
                # لا نمسح قيمة موجودة بقيمة فاضية جاية من الويب (زي scope_label)
                if new_value in (None, "", 0) and old_value not in (None, "", 0):
                    continue
                # الوصف والملاحظة: بنكمّل الفاضي بس، ومش بنستبدل نص المالك بنص أقل تفصيلًا
                if field in FILL_ONLY_FIELDS and old_value not in (None, ""):
                    continue
                changes[field] = new_value
            if changes:
                updated += 1
                if not dry_run:
                    for field, value in changes.items():
                        setattr(current, field, value)
            else:
                unchanged += 1

        if not dry_run:
            await session.commit()

        # توزيع المكتبة بعد الاستيراد (الموجود + اللي هيتضاف)
        if dry_run:
            final = Counter()
            for exam in existing.values():
                final[exam.subject] += 1
            for row in rows:
                if row["slug"] not in existing:
                    final[row["subject"]] += 1
        else:
            final = Counter(
                (
                    await session.execute(
                        select(Exam.subject).where(Exam.is_active.is_(True))
                    )
                ).scalars().all()
            )

    mode = "معاينة (dry-run) — مفيش أي كتابة" if dry_run else "تنفيذ فعلي"
    print(f"وضع التشغيل: {mode}")
    print(f"المصدر: {source}")
    print(f"امتحانات في الملف: {len(rows) + len(skipped)}")
    print(f"هيتضاف: {added}")
    print(f"هيتحدّث: {updated}")
    print(f"من غير تغيير (اتخطى): {unchanged}")
    print(f"اتخطى لسبب: {len(skipped)}")
    for slug, reason in skipped[:15]:
        print(f"   - {slug}: {reason}")
    if len(skipped) > 15:
        print(f"   … و{len(skipped) - 15} غيرهم")
    print("توزيع المكتبة بعد الاستيراد:")
    for subject, count in sorted(final.items(), key=lambda item: (-item[1], item[0])):
        print(f"   {subject}: {count}")
    print(f"الإجمالي: {sum(final.values())}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="استيراد امتحانات الويب إلى مكتبة البوت")
    parser.add_argument(
        "--index",
        default=DEFAULT_INDEX,
        help="مسار أو رابط exams-index.json (الافتراضي: نسخة اللايف)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="معاينة فقط: يحسب اللي هيتضاف/يتحدّث من غير أي كتابة في قاعدة البيانات",
    )
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.index, args.dry_run))
    except (urllib.error.URLError, OSError, ValueError) as error:
        print(f"فشل قراءة الملف: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
