"""هوية قسم المحافل داخل البوت.

القسم لا يجلب صوتًا من أي مصدر خارجي: كل تسجيل يوجّهه المالك إلى البوت،
ويُخزَّن كمرجع `file_id` في جدول `mahfil_recordings`، لا كملف عندنا.
لا نضيف مكانًا ولا تاريخًا ولا رواية لا يذكرها صاحب التسجيل.

القسم يحمل أكثر من قارئ: كل تسجيل ينسب إلى قارئه، فلا يُعرض تسجيل
الحصري تحت المنشاوي ولا العكس.
"""
from __future__ import annotations

import re

MAHAFIL_RECITERS: dict[str, dict] = {
    "minshawi": {
        "reciter": "الشيخ محمد صديق المنشاوي",
        "title": "محافل الشيخ محمد صديق المنشاوي",
        "note": (
            "تسجيلات المحافل التي يضيفها المالك بتوجيهها إلى البوت. "
            "لا نضيف مكانًا أو تاريخًا أو رواية لم يذكرها صاحب التسجيل."
        ),
    },
    "husary": {
        "reciter": "الشيخ محمود خليل الحصري",
        "title": "محافل الشيخ محمود خليل الحصري",
        "note": (
            "تسجيلات المحافل التي يضيفها المالك بتوجيهها إلى البوت. "
            "لا نضيف مكانًا أو تاريخًا أو رواية لم يذكرها صاحب التسجيل."
        ),
    },
}

# توافق خلفي: الاسم القديم كان يحمل قارئًا واحدًا
MAHAFIL_SECTIONS = MAHAFIL_RECITERS

DEFAULT_RECITER = "minshawi"

# لا نَدّعي روايات لم تُوثَّق.
MAHAFIL_RIWAYA_NOTE = (
    "لا يوجد للشيخ تسجيل كامل موثَّق بالقراءات العشر، ولا ننسب تسجيلًا "
    "إلى رواية لم تُذكر معه."
)

# إضافة محفل: المالك يوجّه رسالة صوتية أو ملفًا صوتيًا إلى البوت.
MAHAFIL_IMPORT_HINT = (
    "لإضافة محفل: وجّه رسالة صوتية أو ملفًا صوتيًا (mp3) إلى البوت، "
    "وسيُضاف تلقائيًا إلى القارئ المضبوط بـ /mahfil_reciter."
)

_DIACRITICS = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")


def _normalise_name(text: str) -> str:
    """اسم للمقارنة: بلا تشكيل، بلا «الشيخ»، بمسافات واحدة."""
    t = _DIACRITICS.sub("", str(text or ""))
    t = t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي")
    t = " ".join(t.split())
    for prefix in ("الشيخ ", "الشیخ ", "الشيخ"):
        if t.startswith(prefix):
            t = t[len(prefix):].strip()
    return t


def reciter_slug(value: str | None) -> str | None:
    """معرّف القارئ من معرّفه أو من اسمه الكامل، أو None إن لم يُعرف."""
    if not value:
        return None
    raw = str(value).strip()
    if raw in MAHAFIL_RECITERS:
        return raw
    target = _normalise_name(raw)
    if not target:
        return None
    for slug, meta in MAHAFIL_RECITERS.items():
        names = {_normalise_name(meta["reciter"]), _normalise_name(meta["title"]), _normalise_name(slug)}
        if target in names:
            return slug
    return None


def mahafil_for(slug: str) -> dict | None:
    """بيانات المحافل لقارئ معيّن، أو None إن لم يكن له قسم."""
    return MAHAFIL_RECITERS.get(slug)


def reciter_title(slug: str) -> str:
    meta = MAHAFIL_RECITERS.get(slug)
    return meta["title"] if meta else slug
