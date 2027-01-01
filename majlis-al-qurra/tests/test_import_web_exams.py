"""سكربت استيراد امتحانات الويب: قواعد الخريطة من غير قاعدة بيانات."""
from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "import_web_exams.py"
_spec = importlib.util.spec_from_file_location("import_web_exams", SCRIPT)
assert _spec and _spec.loader
importer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(importer)


def _exam(**over):
    base = {
        "slug": "arabic-exam-10",
        "subject": "arabic",
        "title": "امتحان اللغة العربية",
        "url": "https://example.org/arabic-exam-10.html",
        "chapter": "مراجعة شاملة",
        "chapter_no": 4,
        "level": "مستوى متقدم · مراجعة شاملة",
        "questions": 30,
        "minutes": 90,
        "marks": 30,
    }
    base.update(over)
    return base


def test_chapter_label_carries_the_ordinal():
    row, reason = importer.build_row(_exam(), 1)
    assert reason is None
    assert row["scope"] == "chapter"
    assert "الفصل الرابع" in row["scope_label"]
    assert row["difficulty"] == "hard"
    assert row["questions"] == 30 and row["minutes"] == 90


def test_missing_chapter_no_never_invents_a_number():
    row, _ = importer.build_row(_exam(chapter_no=None, chapter="النحو", level="مستوى متوسط · النحو"), 1)
    assert row["scope"] == "full"
    assert "الفصل" not in row["scope_label"]
    assert row["difficulty"] == "medium"


def test_term_scope_wins_over_chapter():
    row, _ = importer.build_row(_exam(level="مستوى متقدم · الترم الأول كامل"), 1)
    assert row["scope"] == "term"


def test_difficulty_words():
    assert importer._difficulty("صعب جدًا · مسائل") == "hard"
    assert importer._difficulty("مستوى متقدم") == "hard"
    assert importer._difficulty("مستوى متوسط") == "medium"
    assert importer._difficulty("مستوى مبتدئ · أساسيات") == "easy"
    assert importer._difficulty(None) == "medium"


def test_invalid_rows_are_skipped_with_a_reason():
    for bad, needle in (
        (_exam(slug=""), "slug"),
        (_exam(subject="philosophy"), "مادة"),
        (_exam(title=""), "عنوان"),
        (_exam(url="not-a-url"), "رابط"),
    ):
        row, reason = importer.build_row(bad, 1)
        assert row is None
        assert needle in (reason or "")


def test_build_rows_dedupes_slugs():
    index = {
        "subjects": [
            {"id": "arabic", "exams": [_exam(), _exam(title="نسخة مكررة")]},
            {"id": "english", "exams": [_exam(slug="english-exam-1", subject="english", level=None)]},
        ]
    }
    rows, skipped = importer.build_rows(index)
    assert [row["slug"] for row in rows] == ["arabic-exam-10", "english-exam-1"]
    assert skipped and "مكرر" in skipped[0][1]
