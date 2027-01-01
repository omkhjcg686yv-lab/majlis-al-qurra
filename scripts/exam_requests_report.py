#!/usr/bin/env python3
"""تقرير طلبات الامتحانات غير المتوفرة — قراءة فقط، صفر كتابة.

الاستخدام:
    python scripts/exam_requests_report.py            # التقرير كامل
    python scripts/exam_requests_report.py --last 50  # آخر ٥٠ طلبًا بدل ٢٠

السكربت يقرأ جدول exam_requests فقط: لا يضيف ولا يحدّث ولا يحذف، ولا يعمل commit.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path

# السكربت بيتشغّل من جذر الريبو، والحزمة جوه majlis-al-qurra/ — نظبط المسار بنفسه
_HERE = Path(__file__).resolve().parent
for _candidate in (_HERE.parent, _HERE.parent / "majlis-al-qurra"):
    if (_candidate / "bot").is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

SCOPE_NAMES = {
    "lesson": "درس",
    "chapter": "فصل",
    "unit": "وحدة",
    "term": "ترم",
    "full": "منهج كامل",
}
DIFFICULTY_NAMES = {"easy": "سهل", "medium": "متوسط", "hard": "صعب"}
REASON_NAMES = {
    "no_subject": "مفيش امتحانات للمادة",
    "no_scope": "مفيش امتحان بالنطاق المطلوب",
}


def _name(table: dict, key: str | None) -> str:
    if not key:
        return "—"
    return f"{table.get(key, key)} ({key})"


async def run(last: int) -> int:
    from sqlalchemy import select

    from bot.database.db import get_session_factory
    from bot.database.models import ExamRequest

    factory = get_session_factory()
    try:
        async with factory() as session:
            rows = (
                await session.execute(select(ExamRequest).order_by(ExamRequest.id.desc()))
            ).scalars().all()
    except Exception as error:  # noqa: BLE001 - جدول ناقص أو قاعدة غير مهيّأة
        print("تقرير طلبات الامتحانات غير المتوفرة (قراءة فقط)")
        print(f"مش قادر أقرا جدول exam_requests: {error}")
        print("لو الجدول مش موجود، ده معناه إنه لسه ما اتستخدمش.")
        return 0

    total = len(rows)
    print("تقرير طلبات الامتحانات غير المتوفرة (قراءة فقط)")
    print(f"إجمالي الطلبات المسجّلة: {total}")
    if not total:
        print("الجدول فاضي: مفيش أي طلب مسجّل.")
        print("معناه: مفيش طالب طلب امتحان غير موجود — أو الطلبات لسه ما وصلتش.")
        return 0

    subjects = Counter(row.subject or "—" for row in rows)
    scopes = Counter(row.scope or "—" for row in rows)
    difficulties = Counter(row.difficulty or "—" for row in rows)
    reasons = Counter(row.reason or "—" for row in rows)
    statuses = Counter(getattr(row, "status", None) or "—" for row in rows)
    requesters = {row.user_id for row in rows}

    print(f"عدد الطلاب المختلفين: {len(requesters)}")
    print("\nأكتر المواد المطلوبة وغير المتاحة:")
    for key, count in subjects.most_common(10):
        print(f"   {key}: {count}")
    print("\nأكتر النطاقات المطلوبة:")
    for key, count in scopes.most_common(10):
        print(f"   {_name(SCOPE_NAMES, key)}: {count}")
    print("\nالصعوبات المطلوبة:")
    for key, count in difficulties.most_common(10):
        print(f"   {_name(DIFFICULTY_NAMES, key)}: {count}")
    print("\nحالة الطلبات (open = لسه مفتوح):")
    for key, count in statuses.most_common(10):
        print(f"   {key}: {count}")
    print("\nأسباب عدم التوفّر:")
    for key, count in reasons.most_common(10):
        print(f"   {_name(REASON_NAMES, key)}: {count}")

    print(f"\nآخر {min(last, total)} طلب بالتفصيل (الأحدث الأول):")
    for row in rows[:last]:
        when = row.created_at.isoformat(timespec="seconds") if row.created_at else "—"
        text = (row.text or "").replace("\n", " ")[:80]
        print(
            f"   #{row.id} | {when} | user={row.user_id} | "
            f"مادة={row.subject or '—'} | نطاق={_name(SCOPE_NAMES, row.scope)} | "
            f"مستوى={_name(DIFFICULTY_NAMES, row.difficulty)} | "
            f"سبب={_name(REASON_NAMES, row.reason)} | حالة={getattr(row, 'status', None) or '—'}"
        )
        if text:
            print(f"        «{text}»")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="تقرير طلبات الامتحانات غير المتوفرة (قراءة فقط)")
    parser.add_argument("--last", type=int, default=20, help="عدد الطلبات الأخيرة في التفاصيل (افتراضي ٢٠)")
    args = parser.parse_args()
    return asyncio.run(run(max(1, args.last)))


if __name__ == "__main__":
    raise SystemExit(main())
