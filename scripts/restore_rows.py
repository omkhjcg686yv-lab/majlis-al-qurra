#!/usr/bin/env python3
"""يرجّع صفوف نتايج الامتحانات إلى السيرفر بعد استرجاع قاعدة البيانات.

الاستخدام:
    export EXAM_RESULTS_TOKEN=...            # نفس سرّ القراءة على السيرفر
    python scripts/restore_rows.py rows.txt --base https://<host>

السطور بصيغة:  id | الاسم | الموبايل | الدرجة/المجموع | الوقت | exam=اسم الامتحان
(حقل الامتحان اختياري في بعض السطور.)

لا يخترع تواريخ: الوقت يُنقل كما هو من الملف، ولو كان السطر بلا وقت يُرفض.
ولا يكرّر: السيرفر يعرّف الصف بنفس (الاسم، الموبايل، الامتحان، الدرجة، المجموع)،
فإعادة التشغيل آمنة. والسطور التي بلا اسم امتحان تُطابَق بصف موجود لنفس الطالب
بنفس الدرجة والمجموع فتُتخطى بدل ما تتحول لصف مكرر — ما لم تُمرّر --keep-blank-exam.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

LINE_RE = re.compile(r"^(?P<id>\d+)\s*\|\s*(?P<name>[^|]+?)\s*\|\s*(?P<phone>[^|]+?)\s*\|\s*(?P<score>\d+)\s*/\s*(?P<total>\d+)\s*\|\s*(?P<when>[^|]+?)\s*(?:\|\s*exam=(?P<exam>.*))?$")


def parse(path: str) -> tuple[list[dict], list[str]]:
    rows, bad = [], []
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line:
                continue
            match = LINE_RE.match(line)
            if not match:
                bad.append(line)
                continue
            row = {
                "name": match.group("name").strip(),
                "phone": match.group("phone").strip().replace(" ", "").replace("-", ""),
                "exam": (match.group("exam") or "").strip(),
                "score": int(match.group("score")),
                "total": int(match.group("total")),
                "submitted_at": match.group("when").strip(),
            }
            if not re.match(r"^\+?[0-9]{8,15}$", row["phone"]) or not row["submitted_at"]:
                bad.append(line)
                continue
            rows.append(row)
    return rows, bad


def _post(url: str, token: str, rows: list[dict]) -> dict:
    body = json.dumps({"rows": rows}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _existing_rows(base: str, token: str) -> list[dict] | None:
    """كل الصفوف الحالية على السيرفر (صفحات)، أو None لو تعذّر القراءة."""
    rows: list[dict] = []
    cursor = ""
    for _ in range(50):
        url = f"{base}/api/exam-results?limit=500" + (f"&since={cursor}" if cursor else "")
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(request, timeout=60) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None
        batch = body.get("rows") or []
        rows.extend(batch)
        cursor = body.get("next_cursor") or ""
        if not body.get("has_more") or not batch:
            break
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("path")
    parser.add_argument("--base", required=True, help="مثل https://host")
    parser.add_argument("--keep-blank-exam", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--chunk", type=int, default=200)
    args = parser.parse_args()

    rows, bad = parse(args.path)
    print(f"parsed={len(rows)} rejected={len(bad)}")
    for line in bad[:10]:
        print("  rejected:", line[:120])
    if not rows:
        return 2

    if args.dry_run:
        blank = [r for r in rows if not r["exam"]]
        print(f"dry-run: {len(rows)} rows, {len(blank)} بلا اسم امتحان")
        return 0

    token = os.environ.get("EXAM_RESULTS_TOKEN", "").strip()
    if not token:
        print("EXAM_RESULTS_TOKEN is required", file=sys.stderr)
        return 2

    base = args.base.rstrip("/")

    if not args.keep_blank_exam:
        existing = _existing_rows(base, token)
        if existing is None:
            print("تعذر قراءة الصفوف الحالية؛ استخدم --keep-blank-exam لو متأكد", file=sys.stderr)
            return 1
        seen = {
            (r.get("name", "").strip(), r.get("phone", "").strip(), r.get("score"), r.get("total"))
            for r in existing
        }
        kept, dropped = [], 0
        for row in rows:
            if not row["exam"]:
                key = (row["name"], row["phone"], row["score"], row["total"])
                if key in seen:
                    dropped += 1
                    continue
            kept.append(row)
        print(f"blank-exam skipped as duplicates: {dropped}; rows to send: {len(kept)}")
        rows = kept
        if not rows:
            print("nothing to import")
            return 0

    total = {"imported": 0, "updated": 0, "skipped": 0}
    for start in range(0, len(rows), args.chunk):
        chunk = rows[start : start + args.chunk]
        try:
            answer = _post(f"{base}/api/exam-results/import", token, chunk)
        except urllib.error.HTTPError as exc:
            print("failed:", exc.code, exc.read()[:300], file=sys.stderr)
            return 1
        for key in total:
            total[key] += int(answer.get(key, 0))
        print(f"  chunk {start // args.chunk + 1}: {answer}")
    print("done:", total)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
