"""بحث عربي متسامح مع التشكيل: النصوص المخزّنة مشكَّلة، والبحث يأتي بلا تشكيل عادة."""
from __future__ import annotations

from sqlalchemy import func

# الحركات والتشكيل والتطويل
DIACRITICS = "\u064b\u064c\u064d\u064e\u064f\u0650\u0651\u0652\u0640"
ALEF_FORMS = {"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"}


def normalize_arabic(text: str) -> str:
    """إزالة التشكيل وتوحيد الألف حتى يتطابق ما يكتبه المستخدم مع النص المخزّن."""
    out: list[str] = []
    for ch in text:
        if ch in DIACRITICS:
            continue
        out.append(ALEF_FORMS.get(ch, ch))
    return "".join(out)


def normalized_column(column):
    """تعبير SQL يزيل التشكيل من عمود قبل المقارنة (بدون تغيير البيانات المخزّنة)."""
    expr = column
    for ch in DIACRITICS:
        expr = func.replace(expr, ch, "")
    for src, dst in ALEF_FORMS.items():
        expr = func.replace(expr, src, dst)
    return expr
