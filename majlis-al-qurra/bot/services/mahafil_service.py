"""استيراد محافل المالك وقراءتها.

لا صوت يُحفظ عندنا: كل تسجيل يوجّهه المالك إلى البوت يعود بـ `file_id` صالح
للبوت نفسه، فنحفظ المرجع ونعيد إرساله بلا رفع ولا حدّ حجم.

التسمية التوضيحية تُقرأ ولا تُعاد صياغتها: نحفظ سطر العنوان كما هو، ونستخرج
منه رقم السورة ونطاق الآيات والهاشتاقات، ولا نضيف مكانًا ولا تاريخًا ولا رواية.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.seed_mahafil import (
    DEFAULT_RECITER,
    MAHAFIL_RECITERS,
    reciter_slug,
)
from bot.content.surahs import SURAH_BY_NUMBER, SURAHS
from bot.database.models import AppSetting, MahfilRecording, MahfilRecordingSurah

RECITER_TITLE = "الشيخ محمد صديق المنشاوي"
DEFAULT_SECTION_KEY = "mahafil_default_section"
DEFAULT_RECITER_KEY = "mahafil_default_reciter"

# أقسام بوت المصدر كما تظهر في قائمته
SECTIONS: dict[str, str] = {
    "murattal": "المصحف المرتل",
    "radio": "التلاوات الإذاعية",
    "hafalat": "محافل وتلاوات خارجية",
    "video": "تلاوات مرئية",
    "shubah": "مصحف شعبة",
    "adhan": "أذان وإنشاد",
    "gallery": "صور الشيخ",
    "unsorted": "غير مصنّف",
}

# ترتيب الفحص مهم: الأخصّ أولًا حتى لا يبتلع «مصحف» قسم «شعبة»
_SECTION_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gallery", ("صور", "صوره", "صورة", "معرض")),
    ("video", ("فيديو", "مرئي", "مرئيه", "visual")),
    ("shubah", ("شعبة", "شعبه")),
    ("adhan", ("اذان", "انشاد", "ابتهال", "تكبير", "صلاة على النبي")),
    ("radio", ("اذاعي", "اذاعه", "استوديو", "راديو")),
    ("hafalat", ("محفل", "محافل", "حفل", "حفلات", "خارجي", "خارجيه", "مسجد", "ليبي", "اقصى")),
    ("murattal", ("مرتل", "مصحف")),
)

# ما يُزال من التسمية التوضيحية: روابط ومعرّفات وحسابات
_URL_RE = re.compile(r"(https?://\S+|t\.me/\S+|www\.\S+)", re.IGNORECASE)
_HANDLE_RE = re.compile(r"@[\w_]+")
_HASHTAG_RE = re.compile(r"#([\w_\u0600-\u06FF]+)")
_SEGMENT_SPLIT = re.compile(r"[|\n•·]+")
# عبارات دعائية متكررة في التسميات؛ لا تُحذف إن كان المقطع يذكر سورة
_BOILERPLATE_RE = re.compile(
    r"(تابعون|اشترك|قناتنا|جميع الحقوق|حقوق محفوظة|للتواصل|للإعلانات|"
    r"subscribe|follow\s*us|telegram|تليجرام|تيليجرام|بوت)",
    re.IGNORECASE,
)
# تسميات لا تحمل عنوانًا: اسم البوت المصدر أو اسم الشيخ وحده
_EMPTY_TITLES = {
    "al_minshawi_bot",
    "alminshawibot",
    "minshawi",
    "المنشاوي",
    "الشيخ المنشاوي",
    "الشيخ محمد صديق المنشاوي",
    "محمد صديق المنشاوي",
}

MAX_TITLE = 120
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_SURAH_NAME_TO_NUMBER: dict[str, int] = {}
for _surah in SURAHS:
    _SURAH_NAME_TO_NUMBER[_surah.name] = _surah.number
    _SURAH_NAME_TO_NUMBER.setdefault(_surah.name.lstrip("ال"), _surah.number)


def _normalise(text: str) -> str:
    """توحيد الحروف للمطابقة فقط، لا للعرض."""
    out = text.translate(_ARABIC_DIGITS)
    for src, dst in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ى", "ي"), ("ة", "ه"), ("ـ", "")):
        out = out.replace(src, dst)
    return out


def _keep_segment(segment: str) -> bool:
    if not segment:
        return False
    if "سورة" in segment or "سوره" in segment:
        return True
    return _BOILERPLATE_RE.search(segment) is None


def _tidy(text: str) -> str:
    text = _URL_RE.sub(" ", text)
    text = _HANDLE_RE.sub(" ", text)
    segments = [s.strip(" -—–·\t") for s in _SEGMENT_SPLIT.split(text)]
    kept = [s for s in segments if _keep_segment(s)]
    out = " — ".join(kept).strip(" -—–·")
    out = re.sub(r"\s+", " ", out)
    return out[:MAX_TITLE].strip()


def clean_title(
    raw: str | None,
    *,
    file_name: str | None = None,
    index: int | None = None,
) -> str:
    """عنوان من التسمية، ثم من اسم الملف، ثم من الشيخ ورقم التسجيل.

    لا نضيف مكانًا ولا تاريخًا ولا رواية: ما لا يقوله النص لا نكتبه.
    """
    for candidate in (raw, _strip_extension(file_name)):
        title = _tidy(candidate or "")
        if title and title.strip().lower() not in _EMPTY_TITLES:
            return title
    if index is not None:
        return f"تلاوة {RECITER_TITLE} ({index})"
    return f"تلاوة {RECITER_TITLE}"


def _strip_extension(file_name: str | None) -> str | None:
    if not file_name:
        return None
    name = file_name.replace("\\", "/").split("/")[-1]
    if "." in name:
        name = name.rsplit(".", 1)[0]
    return name.replace("_", " ")


def infer_section(text: str, default: str = "unsorted") -> str:
    """قسم المصدر من الهاشتاقات والنص، وإلا القسم الافتراضي للمالك."""
    normalised = _normalise(text)
    for section, keywords in _SECTION_KEYWORDS:
        if any(_normalise(word) in normalised for word in keywords):
            return section
    return default if default in SECTIONS else "unsorted"


def parse_caption(
    raw: str | None,
    *,
    file_name: str | None = None,
    index: int | None = None,
    default_section: str = "unsorted",
) -> dict:
    """عنوان محفوظ + ما نستخرجه من التسمية دون إعادة صياغة."""
    text = (raw or "").strip()
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    title = clean_title(first_line or text, file_name=file_name, index=index)
    hashtags = _HASHTAG_RE.findall(text)
    source_line = first_line or title
    surah = primary_surah(source_line)
    ayah_from, ayah_to = ayah_range_for(source_line, surah)
    return {
        "title": title,
        "hashtags": hashtags,
        "surah_number": surah,
        "ayah_from": ayah_from,
        "ayah_to": ayah_to,
        "section": infer_section(" ".join(hashtags) + " " + text, default_section),
    }


async def get_default_section(session: AsyncSession) -> str:
    setting = await session.get(AppSetting, DEFAULT_SECTION_KEY)
    if setting is None:
        return "unsorted"
    value = setting.value or {}
    section = value.get("section") if isinstance(value, dict) else None
    return section if section in SECTIONS else "unsorted"


async def set_default_section(session: AsyncSession, section: str) -> None:
    setting = await session.get(AppSetting, DEFAULT_SECTION_KEY)
    if setting is None:
        session.add(AppSetting(key=DEFAULT_SECTION_KEY, value={"section": section}))
    else:
        setting.value = {"section": section}
    await session.flush()


async def get_default_reciter(session: AsyncSession) -> str:
    """القارئ الذي تُنسب إليه الاستيرادات الجديدة."""
    setting = await session.get(AppSetting, DEFAULT_RECITER_KEY)
    value = setting.value if setting else None
    raw = value.get("reciter") if isinstance(value, dict) else value
    return reciter_slug(raw) or DEFAULT_RECITER


async def set_default_reciter(session: AsyncSession, reciter: str) -> None:
    setting = await session.get(AppSetting, DEFAULT_RECITER_KEY)
    if setting is None:
        session.add(AppSetting(key=DEFAULT_RECITER_KEY, value={"reciter": reciter}))
    else:
        setting.value = {"reciter": reciter}
    await session.flush()


async def count_recordings(
    session: AsyncSession, reciter: str | None = None, collection: str | None = None
) -> int:
    query = select(func.count(MahfilRecording.id))
    if reciter is not None:
        query = query.where(MahfilRecording.reciter == reciter)
    return (await session.execute(query)).scalar_one()


async def reciter_counts(session: AsyncSession) -> list[tuple[str, int]]:
    """عدد التسجيلات لكل قارئ، بترتيب تسجيل القراء المعروفين."""
    rows = (
        await session.execute(
            select(MahfilRecording.reciter, func.count(MahfilRecording.id)).group_by(
                MahfilRecording.reciter
            )
        )
    ).all()
    counts = {slug: int(total) for slug, total in rows}
    ordered = [(slug, counts[slug]) for slug in MAHAFIL_RECITERS if counts.get(slug)]
    for slug, total in counts.items():
        if slug not in MAHAFIL_RECITERS and total:
            ordered.append((slug, total))
    return ordered


async def list_recordings(session: AsyncSession, offset: int, limit: int) -> list[MahfilRecording]:
    """مرتبة بالسورة ثم الآية ثم وقت الاستيراد: ما لا سورة له يبقى في الآخر."""
    rows = await session.execute(
        select(MahfilRecording)
        .order_by(
            MahfilRecording.surah_number.is_(None),
            MahfilRecording.surah_number,
            MahfilRecording.ayah_from.is_(None),
            MahfilRecording.ayah_from,
            MahfilRecording.imported_at,
            MahfilRecording.id,
        )
        .offset(offset)
        .limit(limit)
    )
    return list(rows.scalars().all())


async def get_recording(session: AsyncSession, recording_id: int) -> MahfilRecording | None:
    return await session.get(MahfilRecording, int(recording_id))


async def import_recording(
    session: AsyncSession,
    *,
    file_id: str,
    file_unique_id: str,
    title: str,
    media_kind: str,
    reciter: str = DEFAULT_RECITER,
    section: str = "unsorted",
    collection: str = "mahafil",
    series: str | None = None,
    source_channel: str | None = None,
    surah_number: int | None = None,
    ayah_from: int | None = None,
    ayah_to: int | None = None,
    hashtags: list[str] | None = None,
    duration: int | None = None,
    file_size: int | None = None,
) -> str:
    """يضيف تسجيلًا أو يحدّثه؛ يرجع added أو known أو restored."""
    row = (
        await session.execute(
            select(MahfilRecording).where(MahfilRecording.file_unique_id == file_unique_id)
        )
    ).scalar_one_or_none()
    tags = " ".join(hashtags or [])
    if row is None:
        session.add(
            MahfilRecording(
                file_unique_id=file_unique_id,
                file_id=file_id,
                title=title,
                media_kind=media_kind,
                reciter=reciter,
                section=section,
                collection=collection,
                series=series,
                source_channel=source_channel,
                surah_number=surah_number,
                ayah_from=ayah_from,
                ayah_to=ayah_to,
                hashtags=tags,
                duration=duration,
                file_size=file_size,
            )
        )
        await session.flush()
        return "added"
    # نفس الملف مرة أخرى: نحدّث المرجع ونرفع علامة الحاجة لإعادة التوجيه
    restored = row.needs_reimport or not row.file_id
    row.file_id = file_id
    row.needs_reimport = False
    if duration is not None:
        row.duration = duration
    if file_size is not None:
        row.file_size = file_size
    if tags:
        row.hashtags = tags
    if row.section == "unsorted" and section != "unsorted":
        row.section = section
    await session.flush()
    return "restored" if restored else "known"


async def mark_needs_reimport(session: AsyncSession, row: MahfilRecording) -> None:
    """تيليجرام رفض المعرّف: ننساه ونطلب إعادة توجيه بدل إظهار خطأ."""
    row.file_id = ""
    row.needs_reimport = True
    await session.flush()


async def clear_recordings(session: AsyncSession) -> int:
    total = await count_recordings(session)
    await session.execute(delete(MahfilRecordingSurah))
    await session.execute(delete(MahfilRecording))
    await session.flush()
    return total


# ---------------------------------------------------------------------------
# النسخة الدائمة: ملف بذرة في المستودع + تصدير للمالك
#
# تحذير: معرّفات file_id صالحة لهذا البوت وتوكنه فقط. لو أُلغي التوكن أو
# أُنشئ بوت جديد، تصبح كل المراجع في ملف البذرة غير صالحة، ولا بد من إعادة
# بناء الملف بتوجيه التسجيلات من جديد ثم تصديرها بـ /mahfil_export.
# ---------------------------------------------------------------------------

SEED_PATH = Path(__file__).resolve().parent.parent / "content" / "mahafil_seed.json"


def seed_payload(rows: list[MahfilRecording]) -> dict:
    """الشكل الذي يُصدَّر ويُحفظ كبذرة: القارئ مع كل عنصر لا مرة واحدة."""
    return {
        "version": 2,
        "items": [
            {
                "file_id": row.file_id,
                "file_unique_id": row.file_unique_id,
                "title": row.title,
                "media_kind": row.media_kind,
                "reciter": row.reciter,
                "section": row.section,
                "surah_number": row.surah_number,
                "ayah_from": row.ayah_from,
                "ayah_to": row.ayah_to,
                "hashtags": row.hashtags.split() if row.hashtags else [],
                "duration": row.duration,
                "file_size": row.file_size,
                "collection": row.collection,
                "series": row.series,
                "source_channel": row.source_channel,
            }
            for row in rows
        ],
    }


async def export_payload(session: AsyncSession) -> dict:
    rows = list(
        (await session.execute(select(MahfilRecording).order_by(MahfilRecording.id))).scalars().all()
    )
    return seed_payload(rows)


def load_seed(path: Path | None = None) -> list[dict]:
    """يقرأ ملف البذرة إن وُجد؛ أي خطأ يعني بذرة غير صالحة فلا نكسر التشغيل."""
    target = path or SEED_PATH
    if not target.exists():
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    items = data.get("items")
    if not isinstance(items, list):
        return []
    # توافق خلفي: بذرة قديمة تحمل القارئ مرة واحدة في أعلى الملف
    fallback = reciter_slug(data.get("reciter")) or DEFAULT_RECITER
    clean: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        entry = dict(item)
        entry["reciter"] = reciter_slug(item.get("reciter")) or fallback
        clean.append(entry)
    return clean


SEED_STATE_KEY = "mahafil_seed_state"


def seed_digest(path: Path | None = None) -> str:
    """بصمة ملف البذرة: تغيّرها وحده يعني أن هناك ما يُدمج."""
    target = path or SEED_PATH
    try:
        return hashlib.sha256(target.read_bytes()).hexdigest()
    except OSError:
        return ""


async def _seed_state(session: AsyncSession) -> dict:
    setting = await session.get(AppSetting, SEED_STATE_KEY)
    return dict(setting.value or {}) if setting else {}


async def _save_seed_state(session: AsyncSession, digest: str, count: int) -> None:
    setting = await session.get(AppSetting, SEED_STATE_KEY)
    value = {"sha": digest, "count": count}
    if setting is None:
        session.add(AppSetting(key=SEED_STATE_KEY, value=value))
    else:
        setting.value = value
    await session.flush()


async def sync_seed(session: AsyncSession) -> dict:
    """يدمج البذرة ويبني الفهرس إن لزم فقط.

    الإقلاع العادي لا يعيد إدخال 2181 تسجيلًا ولا يعيد بناء فهرس السور:
    إن كانت البصمة كما هي وعدد الصفوف كما تركناه، فالشغل مكتمل.
    القاعدة الآمنة: جدول فارغ يُدمج دائمًا مهما كانت البصمة.
    """
    digest = seed_digest()
    state = await _seed_state(session)
    total = await count_recordings(session)
    unchanged = bool(digest) and state.get("sha") == digest and state.get("count") == total
    if total and unchanged:
        return {"skipped": True, "total": total}
    merged = await merge_seed(session)
    rederived = await rederive_sections(session)
    stats = await reindex_surahs(session)
    await session.flush()
    await _save_seed_state(session, digest, await count_recordings(session))
    return {
        "skipped": False,
        "total": await count_recordings(session),
        "merged": merged,
        "rederived": rederived,
        "index": stats,
    }


async def merge_seed(
    session: AsyncSession, items: list[dict] | None = None, collection: str = "mahafil"
) -> dict:
    """يدمج البذرة مع ما استُورد مباشرة: لا تكرار، والمعرّف الحيّ يبقى الأحدث."""
    records = load_seed() if items is None else items
    added = known = 0
    # استعلام واحد لكل 500 معرّف بدل استعلام لكل عنصر: آلاف الصفوف عند الإقلاع
    wanted = [(item.get("file_unique_id") or "").strip() for item in records]
    existing: dict[str, MahfilRecording | None] = {}
    for start in range(0, len(wanted), 500):
        chunk = [uid for uid in wanted[start : start + 500] if uid]
        if not chunk:
            continue
        rows = (
            await session.execute(
                select(MahfilRecording).where(MahfilRecording.file_unique_id.in_(chunk))
            )
        ).scalars().all()
        for row in rows:
            existing[row.file_unique_id] = row
    for item in records:
        unique = (item.get("file_unique_id") or "").strip()
        if not unique:
            continue
        if unique in existing and existing[unique] is None:
            continue  # مكرر داخل البذرة نفسها
        row = existing.get(unique)
        reciter = reciter_slug(item.get("reciter")) or DEFAULT_RECITER
        if row is None:
            session.add(
                MahfilRecording(
                    file_unique_id=unique,
                    reciter=reciter,
                    file_id=(item.get("file_id") or "").strip(),
                    title=(item.get("title") or "").strip() or RECITER_TITLE,
                    media_kind=(item.get("media_kind") or "audio"),
                    section=(item.get("section") or "unsorted"),
                    collection=(item.get("collection") or collection),
                    series=item.get("series"),
                    source_channel=item.get("source_channel"),
                    surah_number=item.get("surah_number"),
                    ayah_from=item.get("ayah_from"),
                    ayah_to=item.get("ayah_to"),
                    hashtags=" ".join(item.get("hashtags") or []),
                    duration=item.get("duration"),
                    file_size=item.get("file_size"),
                )
            )
            existing[unique] = None
            added += 1
        else:
            # صفّ حيّ موجود: لا نستبدل مرجعه بمرجع قديم من البذرة
            if not row.file_id and item.get("file_id"):
                row.file_id = item["file_id"]
                row.needs_reimport = False
            # البذرة هي المرجع في نسبة التسجيل إلى قارئه
            if row.reciter != reciter:
                row.reciter = reciter
            known += 1
    await session.flush()
    return {"added": added, "known": known}


# ---------------------------------------------------------------------------
# التصفح: أقسام ثم سور ثم عناصر
# ---------------------------------------------------------------------------

_DIACRITICS_RE = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")


def strip_diacritics(text: str) -> str:
    """إزالة التشكيل والتطويل للمطابقة فقط."""
    return _DIACRITICS_RE.sub("", text or "")


def surah_number_from_text(text: str) -> int | None:
    """رقم السورة من اسمها مكتوبًا، مع أو بدون تشكيل أو «ال» أو همزات."""
    cleaned = _normalise(strip_diacritics(text or "")).strip()
    if not cleaned:
        return None
    if cleaned.isdigit() and 1 <= int(cleaned) <= 114:
        return int(cleaned)
    best = None
    for name, number in _SURAH_NAME_TO_NUMBER.items():
        candidate = _normalise(strip_diacritics(name))
        if candidate and candidate in cleaned:
            if best is None or len(candidate) > best[0]:
                best = (len(candidate), number)
    return best[1] if best else None


def surah_label(number: int | None) -> str:
    if number is None:
        return "بلا سورة"
    surah = SURAH_BY_NUMBER.get(number)
    return f"سورة {surah.name}" if surah else f"سورة {number}"


async def section_counts(
    session: AsyncSession, reciter: str | None = None
) -> list[tuple[str, int]]:
    """عدد العناصر في كل قسم، بترتيب أقسام المصدر ثم ما لا قسم له."""
    query = select(MahfilRecording.section, func.count(MahfilRecording.id)).group_by(
        MahfilRecording.section
    )
    if reciter is not None:
        query = query.where(MahfilRecording.reciter == reciter)
    rows = (await session.execute(query)).all()
    counts = {section: int(total) for section, total in rows}
    ordered = [(key, counts[key]) for key in SECTIONS if counts.get(key)]
    for key, total in counts.items():
        if key not in SECTIONS and total:
            ordered.append((key, total))
    return ordered


async def surah_counts(
    session: AsyncSession, section: str, reciter: str | None = None
) -> list[tuple[int | None, int]]:
    query = (
        select(MahfilRecording.surah_number, func.count(MahfilRecording.id))
        .where(MahfilRecording.section == section)
        .group_by(MahfilRecording.surah_number)
        .order_by(MahfilRecording.surah_number.is_(None), MahfilRecording.surah_number)
    )
    if reciter is not None:
        query = query.where(MahfilRecording.reciter == reciter)
    rows = (await session.execute(query)).all()
    return [(surah, int(total)) for surah, total in rows]


def _scope(reciter: str | None, section: str | None, surah: int | None):
    conditions = []
    if reciter is not None:
        conditions.append(MahfilRecording.reciter == reciter)
    if section is not None:
        conditions.append(MahfilRecording.section == section)
    if surah is not None:
        conditions.append(MahfilRecording.surah_number == surah)
    return conditions


async def count_in(
    session: AsyncSession,
    *,
    reciter: str | None = None,
    section: str | None = None,
    surah: int | None = None,
) -> int:
    query = select(func.count(MahfilRecording.id))
    for condition in _scope(reciter, section, surah):
        query = query.where(condition)
    return (await session.execute(query)).scalar_one()


async def list_in(
    session: AsyncSession,
    *,
    reciter: str | None = None,
    section: str | None = None,
    surah: int | None = None,
    offset: int = 0,
    limit: int = 6,
) -> list[MahfilRecording]:
    query = select(MahfilRecording)
    for condition in _scope(reciter, section, surah):
        query = query.where(condition)
    query = (
        query.order_by(
            MahfilRecording.surah_number.is_(None),
            MahfilRecording.surah_number,
            MahfilRecording.ayah_from.is_(None),
            MahfilRecording.ayah_from,
            MahfilRecording.id,
        )
        .offset(offset)
        .limit(limit)
    )
    return list((await session.execute(query)).scalars().all())


async def set_section_for_item(session: AsyncSession, recording_id: int, section: str) -> bool:
    row = await session.get(MahfilRecording, int(recording_id))
    if row is None:
        return False
    row.section = section
    await session.flush()
    return True


async def set_section_for_surah(
    session: AsyncSession,
    *,
    reciter: str | None = None,
    section: str,
    surah: int | None,
    new_section: str,
) -> int:
    query = select(MahfilRecording).where(MahfilRecording.section == section)
    if reciter is not None:
        query = query.where(MahfilRecording.reciter == reciter)
    if surah is None:
        query = query.where(MahfilRecording.surah_number.is_(None))
    else:
        query = query.where(MahfilRecording.surah_number == surah)
    rows = list((await session.execute(query)).scalars().all())
    for row in rows:
        row.section = new_section
    await session.flush()
    return len(rows)


async def rederive_sections(session: AsyncSession, reciter: str | None = None) -> int:
    """يعيد تصنيف ما لم يُصنَّف من هاشتاقات المصدر وعنوانه.

    ما رُفع قبل وجود عمود القسم يبقى بلا قسم؛ الهاشتاق هو ما يضعه في مكانه
    الصحيح بأثر رجعي، وما لا يتضح يبقى «غير مصنّف» بدل تخمين خاطئ.
    """
    query = select(MahfilRecording).where(MahfilRecording.section == "unsorted")
    if reciter is not None:
        query = query.where(MahfilRecording.reciter == reciter)
    rows = list((await session.execute(query)).scalars().all())
    fixed = 0
    for row in rows:
        text = " ".join([row.hashtags or "", row.title or ""]).strip()
        inferred = infer_section(text, "unsorted")
        if inferred != "unsorted":
            row.section = inferred
            fixed += 1
    await session.flush()
    return fixed


# ---------------------------------------------------------------------------
# قراءة العنوان: السورة الأساسية، كل السور المذكورة، ونطاق الآيات
# ---------------------------------------------------------------------------

# تاريخ يوم-شهر-سنة، وسنة هجرية أو ميلادية، وأرقام متصلة بأسماء الشهور
_DATE_PATTERNS = (
    re.compile(r"\d{1,2}\s*[-/.]\s*\d{1,2}\s*[-/.]\s*\d{2,4}"),
    re.compile(r"\d{3,4}\s*(?:هـ|ه\b|م\b|ah|ad)", re.IGNORECASE),
    re.compile(r"(?:رمضان|شعبان|رجب|محرم|صفر|ربيع|جمادى|شوال|ذو)\s*\d{1,2}"),
    re.compile(r"\d{1,2}\s*(?:رمضان|شعبان|رجب|محرم|صفر|شوال)"),
)
_LEADING_INDEX_RE = re.compile(r"^\s*\d{1,3}\s*[-–.)]\s*")
_AYAH_RANGE_RE = re.compile(r"(\d{1,3})\s*(?:-|–|—|ـ|إلى|الى)\s*(\d{1,3})")


def _strip_dates(text: str) -> str:
    out = text
    for pattern in _DATE_PATTERNS:
        out = pattern.sub(" ", out)
    return out


def _word_pattern(name: str) -> re.Pattern:
    """اسم السورة ككلمة مستقلة، حتى لا تُطابق «الحج» داخل «الحجة»."""
    return re.compile(rf"(?<![\u0621-\u064a]){re.escape(name)}(?![\u0621-\u064a])")


_SURAH_WORD_PATTERNS: tuple[tuple[int, re.Pattern], ...] = tuple(
    (number, _word_pattern(_normalise(strip_diacritics(name))))
    for name, number in sorted(_SURAH_NAME_TO_NUMBER.items(), key=lambda kv: -len(kv[0]))
)


def surahs_in_title(title: str) -> list[int]:
    """كل سور العنوان بترتيب ظهورها، بلا تكرار."""
    cleaned = _normalise(strip_diacritics(_strip_dates(title or "")))
    found: list[tuple[int, int]] = []
    for number, pattern in _SURAH_WORD_PATTERNS:
        match = pattern.search(cleaned)
        if match:
            found.append((match.start(), number))
    found.sort()
    ordered: list[int] = []
    for _, number in found:
        if number not in ordered:
            ordered.append(number)
    return ordered


def primary_surah(title: str) -> int | None:
    """السورة التي يبدأ بها التسجيل: ما بعد رقم الترقيم، ثم أول سورة مذكورة."""
    body = _LEADING_INDEX_RE.sub("", title or "")
    named = surahs_in_title(body)
    return named[0] if named else None


def ayah_range_for(title: str, surah_number: int | None) -> tuple[int | None, int | None]:
    """نطاق الآيات بعد إسقاط التواريخ، وبلا نطاق مستحيل لعدد آيات السورة."""
    if surah_number is None:
        return None, None
    surah = SURAH_BY_NUMBER.get(surah_number)
    if surah is None:
        return None, None
    cleaned = _normalise(strip_diacritics(_strip_dates(_LEADING_INDEX_RE.sub("", title or ""))))
    match = _AYAH_RANGE_RE.search(cleaned)
    if not match:
        return None, None
    first, last = int(match.group(1)), int(match.group(2))
    if first > last:
        first, last = last, first
    # نطاق لا يمكن أن يوجد في هذه السورة: نُسقطه بدل عرضه خطأ
    if first < 1 or last > surah.ayahs:
        return None, None
    return first, last


async def reindex_surahs(session: AsyncSession, reciter: str | None = None) -> dict:
    """يعيد بناء فهرس السور ونطاقات الآيات من العناوين المحفوظة.

    لا يمسّ ملف البذرة: القراءة من العناوين المخزّنة عند التشغيل أو بطلب المالك.
    """
    row_query = select(MahfilRecording)
    if reciter is not None:
        row_query = row_query.where(MahfilRecording.reciter == reciter)
    rows = list((await session.execute(row_query)).scalars().all())
    if reciter is None:
        await session.execute(delete(MahfilRecordingSurah))
    else:
        ids = select(MahfilRecording.id).where(MahfilRecording.reciter == reciter)
        await session.execute(
            delete(MahfilRecordingSurah).where(MahfilRecordingSurah.recording_id.in_(ids))
        )
    indexed = ranges_dropped = primary_changed = 0
    for row in rows:
        named = surahs_in_title(row.title)
        primary = named[0] if named else None
        if primary != row.surah_number:
            row.surah_number = primary
            primary_changed += 1
        first, last = ayah_range_for(row.title, primary)
        if (first, last) != (row.ayah_from, row.ayah_to):
            if first is None and (row.ayah_from or row.ayah_to):
                ranges_dropped += 1
            row.ayah_from, row.ayah_to = first, last
        for number in named:
            session.add(
                MahfilRecordingSurah(recording_id=row.id, surah_number=number)
            )
            indexed += 1
    await session.flush()
    return {
        "indexed": indexed,
        "primary_changed": primary_changed,
        "ranges_dropped": ranges_dropped,
    }


async def recordings_for_surah(
    session: AsyncSession, surah: int, offset: int, limit: int, reciter: str | None = None
) -> list[MahfilRecording]:
    query = (
        select(MahfilRecording)
        .join(MahfilRecordingSurah, MahfilRecordingSurah.recording_id == MahfilRecording.id)
        .where(MahfilRecordingSurah.surah_number == surah)
        .order_by(
            MahfilRecording.reciter,
            MahfilRecording.surah_number,
            MahfilRecording.ayah_from,
            MahfilRecording.id,
        )
        .offset(offset)
        .limit(limit)
    )
    if reciter is not None:
        query = query.where(MahfilRecording.reciter == reciter)
    rows = await session.execute(query)
    return list(rows.scalars().all())


async def count_for_surah(
    session: AsyncSession, surah: int, reciter: str | None = None
) -> int:
    query = select(func.count(MahfilRecordingSurah.recording_id)).where(
        MahfilRecordingSurah.surah_number == surah
    )
    if reciter is not None:
        query = query.join(
            MahfilRecording, MahfilRecording.id == MahfilRecordingSurah.recording_id
        ).where(MahfilRecording.reciter == reciter)
    return (await session.execute(query)).scalar_one()


# ---------------------------------------------------------------------------
# قسم «معاذ عليان»: نفس نموذج المراجع، بمجموعة محتوى مستقلة
# ---------------------------------------------------------------------------

MAHAFIL = "mahafil"
MUADH = "muadh"
MUADH_TITLE = "معاذ عليان"
MUADH_DEFAULT_SERIES = "بدون سلسلة"
MUADH_KIND_LABELS: dict[str, str] = {
    "video": "فيديو",
    "audio": "صوت",
    "voice": "رسالة صوتية",
    "document": "ملف",
}
# مصادر معاذ عليان المعروفة: تُطابق اسم مستخدم القناة أو الجروب
MUADH_SOURCES = {"moazvideos", "reelsmoaz"}
MUADH_SEED_PATH = Path(__file__).resolve().parent.parent / "content" / "muadh_seed.json"
MUADH_SEED_STATE_KEY = "muadh_seed_state"

_SERIES_SPLIT_RE = re.compile(r"\s*[|•·:،]\s*|\s+[-–—]\s+")
_SERIES_EPISODE_RE = re.compile(
    r"[\s\-–—:(\[]*(?:الحلقة|حلقات|الجزء|حلقة|جزء)?\s*[\d٠-٩]+\s*[)\]]*\s*$"
)


_MUADH_TAG_RE = re.compile(r"#[^\s#]+")
_MUADH_URL_RE = re.compile(r"https?://\S+")


def hashtags_in(text: str | None) -> list[str]:
    """الوسوم في نص منشور، بلا علامة #."""
    return _HASHTAG_RE.findall(text or "")


def clean_muadh_title(raw: str | None) -> str:
    """عنوان من نص المنشور نفسه: بلا وسوم ولا روابط ولا أسطر زائدة."""
    text = _MUADH_TAG_RE.sub(" ", raw or "")
    text = _MUADH_URL_RE.sub(" ", text)
    text = " ".join(text.split())
    return text[:200]


def looks_unreadable_title(text: str | None) -> bool:
    """عنوان غير مقروء: تجزئة أو أرقام متسلسلة أو لاتيني عشوائي بلا كلمات.

    عنوان مثل ``AQNvOY2VVPZNIZsFFO1GYYL XWM9ymq`` أو ``12389421049318309``
    ليس عنوانًا، ويُستبدل بالعنوان المحايد بدل عرض نص لا يفهمه أحد.
    """
    t = (text or "").strip()
    if not t:
        return True
    letters = [ch for ch in t if ch.isalpha()]
    digits = sum(1 for ch in t if ch.isdigit())
    if letters:
        latin = sum(1 for ch in letters if ch.isascii())
        if latin / len(letters) > 0.6:
            return True
    else:
        return True
    if digits / len(t) > 0.4:
        return True
    if re.search(r"\d{6,}", t):
        return True
    words = t.split()
    if len(words) == 1 and len(t) > 14:
        return True
    return False


def muadh_title(raw: str | None, *, index: int | None = None) -> str:
    """عنوان قسم معاذ: نص المنشور فقط، وإلا عنوان محايد.

    لا اسم ملف خام ولا مسار المحافل: لا قارئ ولا وصف تلاوة، فالمحتوى ليس تلاوة.
    """
    for line in (raw or "").splitlines():
        cleaned = clean_muadh_title(line)
        if cleaned and not looks_unreadable_title(cleaned):
            return cleaned
    if index is not None:
        return f"{MUADH_TITLE} — {index}"
    return MUADH_TITLE


def series_from_title(title: str | None) -> str | None:
    """اسم السلسلة من العنوان: المقطع الأول قبل الفاصل، بلا رقم حلقة في آخره."""
    text = (title or "").strip()
    if not text:
        return None
    parts = _SERIES_SPLIT_RE.split(text, maxsplit=1)
    first = parts[0].strip()
    had_separator = len(parts) > 1
    first = _SERIES_EPISODE_RE.sub("", first).strip(" -–—:،|")
    if len(first) < 3:
        return None
    # كلمة واحدة بلا فاصل ليست سلسلة، بل عنوان مقطع مفرد
    if not had_separator and len(first.split()) < 2:
        return None
    return first[:120]


def series_from_hashtags(tags: list[str] | None) -> str | None:
    """اسم السلسلة من هاشتاق مثل #سلسلة_أسماء_الله (الوسم قد يأتي بعلامة #)."""
    for tag in tags or []:
        cleaned = (tag or "").lstrip("#")
        if cleaned.startswith("سلسلة_"):
            return cleaned[len("سلسلة_"):].replace("_", " ").strip()[:120] or None
    return None


def collection_for_chat(username: str | None, title: str | None) -> str | None:
    """يحدد المجموعة من مصدر التحويل: قنوات/جروبات معاذ عليان."""
    handle = (username or "").lstrip("@").lower()
    if handle in MUADH_SOURCES:
        return MUADH
    if title and "معاذ" in title and "عليان" in title:
        return MUADH
    return None


def _muadh_conditions(kind: str | None = None, series: str | None = None) -> list:
    conditions = [MahfilRecording.collection == MUADH]
    if kind:
        conditions.append(MahfilRecording.media_kind == kind)
    if series:
        conditions.append(MahfilRecording.series == series)
    return conditions


async def muadh_total(session: AsyncSession) -> int:
    return int(
        (
            await session.execute(
                select(func.count(MahfilRecording.id)).where(
                    MahfilRecording.collection == MUADH
                )
            )
        ).scalar_one()
    )


async def muadh_kind_counts(session: AsyncSession) -> list[tuple[str, int]]:
    rows = (
        await session.execute(
            select(MahfilRecording.media_kind, func.count(MahfilRecording.id))
            .where(MahfilRecording.collection == MUADH)
            .group_by(MahfilRecording.media_kind)
        )
    ).all()
    counts = {kind: int(total) for kind, total in rows}
    ordered = [(kind, counts[kind]) for kind in MUADH_KIND_LABELS if counts.get(kind)]
    for kind, total in counts.items():
        if kind not in MUADH_KIND_LABELS and total:
            ordered.append((kind, total))
    return ordered


async def muadh_series_counts(
    session: AsyncSession, limit: int = 10
) -> list[tuple[str, int]]:
    rows = (
        await session.execute(
            select(MahfilRecording.series, func.count(MahfilRecording.id))
            .where(MahfilRecording.collection == MUADH)
            .group_by(MahfilRecording.series)
            .order_by(func.count(MahfilRecording.id).desc())
        )
    ).all()
    out: list[tuple[str, int]] = []
    for series, total in rows:
        if not series or series == MUADH_DEFAULT_SERIES:
            continue
        out.append((series, int(total)))
        if len(out) >= limit:
            break
    return out


async def muadh_count(
    session: AsyncSession, *, kind: str | None = None, series: str | None = None
) -> int:
    query = select(func.count(MahfilRecording.id))
    for condition in _muadh_conditions(kind, series):
        query = query.where(condition)
    return int((await session.execute(query)).scalar_one())


async def muadh_list(
    session: AsyncSession,
    *,
    kind: str | None = None,
    series: str | None = None,
    offset: int = 0,
    limit: int = 6,
) -> list[MahfilRecording]:
    """الأحدث أولًا: القسم محاضرات ومقاطع، فالتاريخ هو الترتيب الطبيعي."""
    query = select(MahfilRecording)
    for condition in _muadh_conditions(kind, series):
        query = query.where(condition)
    query = query.order_by(MahfilRecording.id.desc()).offset(offset).limit(limit)
    return list((await session.execute(query)).scalars().all())


async def muadh_search(
    session: AsyncSession, query: str, limit: int = 10
) -> list[MahfilRecording]:
    """بحث في العنوان والسلسلة والهاشتاجات، بتجاهل التشكيل والهمزات."""
    needle = strip_diacritics(_normalise(query or "")).strip()
    if len(needle) < 2:
        return []
    rows = list(
        (
            await session.execute(
                select(MahfilRecording)
                .where(MahfilRecording.collection == MUADH)
                .order_by(MahfilRecording.id.desc())
                .limit(3000)
            )
        ).scalars().all()
    )
    hits: list[MahfilRecording] = []
    for row in rows:
        haystack = strip_diacritics(
            _normalise(f"{row.title} {row.series or ''} {row.hashtags or ''}")
        )
        if needle in haystack:
            hits.append(row)
            if len(hits) >= limit:
                break
    return hits


async def muadh_payload(session: AsyncSession) -> dict:
    rows = list(
        (
            await session.execute(
                select(MahfilRecording)
                .where(MahfilRecording.collection == MUADH)
                .order_by(MahfilRecording.id)
            )
        ).scalars().all()
    )
    payload = seed_payload(rows)
    payload["collection"] = MUADH
    return payload


async def sync_muadh_seed(session: AsyncSession) -> dict:
    """يدمج بذرة معاذ الملتزمة في المستودع إن تغيّرت، فلا تضيع مع أول deploy."""
    if not MUADH_SEED_PATH.exists():
        return {"skipped": True, "total": await muadh_total(session)}
    try:
        digest = hashlib.sha256(MUADH_SEED_PATH.read_bytes()).hexdigest()
    except OSError:
        return {"skipped": True, "total": await muadh_total(session)}
    setting = await session.get(AppSetting, MUADH_SEED_STATE_KEY)
    state = dict(setting.value or {}) if setting else {}
    total = await muadh_total(session)
    if state.get("sha") == digest and state.get("count") == total and total:
        return {"skipped": True, "total": total}
    merged = await merge_seed(session, load_seed(MUADH_SEED_PATH), collection=MUADH)
    value = {"sha": digest, "count": await muadh_total(session)}
    if setting is None:
        session.add(AppSetting(key=MUADH_SEED_STATE_KEY, value=value))
    else:
        setting.value = value
    await session.flush()
    return {"skipped": False, "total": value["count"], "merged": merged}
