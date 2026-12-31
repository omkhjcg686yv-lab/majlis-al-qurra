"""تنفيذ طلبات المستخدم عبر المساعد الذكي: إرسال تلاوة سورة، آية، حديث، ذكر."""
from __future__ import annotations

import asyncio
import html
import logging
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import httpx
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.reciter_availability import available_surahs, is_surah_available, surah_count
from bot.content.surahs import SURAH_BY_NUMBER, SURAHS, SurahInfo
from bot.database.models import Dhikr, DhikrCategory, Hadith, Reciter
from bot.services import quran_service
from bot.services.http import HttpError
from bot.services.stats_service import record_event

logger = logging.getLogger(__name__)

# حد آمن أقل من حد تيليجرام (50 ميجابايت) للصوت
SAFE_AUDIO_BYTES = 45 * 1024 * 1024
HARD_AUDIO_BYTES = 49 * 1024 * 1024

_DIACRITICS = re.compile(r"[ؗ-ًؚ-ٰٟۖ-ۭـ]")
_TRANSLATE = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4", "٥": "5", "٦": "6", "٧": "7",
    "٨": "8", "٩": "9",
})


def normalize_ar(text: str | None) -> str:
    """تطبيع النص العربي للبحث والمطابقة."""
    s = _DIACRITICS.sub("", str(text or ""))
    s = s.translate(_TRANSLATE)
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _compact(text: str | None) -> str:
    return normalize_ar(text).replace(" ", "")


# ألقاب مركبة تُفحص قبل الألقاب الأساسية (مثل: الحصري المجوَّد، المنشاوي المعلِّم)
_COMBINED_RAW: list[tuple[str, str]] = [
    ("الحصري المعلم", "husary_muallim"),
    ("المصحف المعلم للحصري", "husary_muallim"),
    ("المصحف المعلم الحصري", "husary_muallim"),
    ("حصري معلم", "husary_muallim"),
    ("الحصري المجود", "husary_mujawwad"),
    ("الحصري مجود", "husary_mujawwad"),
    ("مجود الحصري", "husary_mujawwad"),
    ("حصري مجود", "husary_mujawwad"),
    ("الحصري برواية ورش", "husary_warsh"),
    ("الحصري ورش", "husary_warsh"),
    ("ورش للحصري", "husary_warsh"),
    ("الحصري برواية الدوري", "husary_duri"),
    ("الحصري الدوري", "husary_duri"),
    ("الدوري للحصري", "husary_duri"),
    ("الحصري برواية قالون", "husary_qalun"),
    ("الحصري قالون", "husary_qalun"),
    ("قالون للحصري", "husary_qalun"),
    ("المنشاوي المجود", "minshawi_mujawwad"),
    ("المنشاوي مجود", "minshawi_mujawwad"),
    ("منشاوي مجود", "minshawi_mujawwad"),
    ("مجود المنشاوي", "minshawi_mujawwad"),
    ("المنشاوي المصحف المعلم", "minshawi_muallim"),
    ("المصحف المعلم للمنشاوي", "minshawi_muallim"),
    ("المصحف المعلم المنشاوي", "minshawi_muallim"),
    ("المنشاوي المعلم", "minshawi_muallim"),
    ("منشاوي معلم", "minshawi_muallim"),
    ("المنشاوي 1387", "minshawi_1387"),
    ("منشاوي 1387", "minshawi_1387"),
    ("تسجيل 1387", "minshawi_1387"),
    ("محمود علي البنا المجود", "banna_mujawwad"),
    ("محمود علي البنا مجود", "banna_mujawwad"),
    ("البنا المجود", "banna_mujawwad"),
    ("البنا مجود", "banna_mujawwad"),
    ("عبد الباسط المجود", "abdulbasit_mujawwad"),
    ("عبد الباسط مجود", "abdulbasit_mujawwad"),
    ("عبدالباسط مجود", "abdulbasit_mujawwad"),
    ("عبد الباسط عبد الصمد المجود", "abdulbasit_mujawwad"),
    ("مصطفى إسماعيل المجود", "mustafa_ismail_mujawwad"),
    ("مصطفى إسماعيل مجود", "mustafa_ismail_mujawwad"),
    ("مصطفى اسماعيل مجود", "mustafa_ismail_mujawwad"),
    ("عبد الباسط ورش", "abdulbasit_warsh"),
    ("عبدالباسط ورش", "abdulbasit_warsh"),
    ("عبد الباسط رواية ورش", "abdulbasit_warsh"),
    ("محمد أيوب متميز", "muhammad_ayyoub_mumayyaz"),
    ("أيوب متميز", "muhammad_ayyoub_mumayyaz"),
    ("الطبلاوي المجود", "tablawi_mujawwad"),
    ("الطبلاوي مجود", "tablawi_mujawwad"),
    ("محمد عبدالكريم ورش", "muhammad_abdulkareem_warsh"),
    ("عبدالكريم ورش", "muhammad_abdulkareem_warsh"),
    ("عبدالحكيم الدوري", "muhammad_abdullah_duri"),
    ("عبدالحكيم ابن كثير", "muhammad_abdullah_bazzi"),
    ("الحذيفي قالون", "ali_hudhaifi_qalun"),
    ("الحذيفي شعبة", "ali_hudhaifi_shuba"),
    ("عبدالبارئ المعلم", "abdulbari_muhammad_muallim"),
    ("عبد الباري المعلم", "abdulbari_muhammad_muallim"),
    ("عبدالرشيد صوفي خلف", "abdulrasheed_sufi_khalaf"),
    ("عبدالرشيد صوفي السوسي", "abdulrasheed_sufi_susi"),
    ("عبدالرشيد صوفي حفص", "abdulrasheed_sufi_hafs"),
    ("المعصراوي يعقوب", "ahmad_masarawi_yaqoub"),
    ("صابر عبدالحكم مجود", "saber_abdulhakam_5"),
]

_BASE_RAW: list[tuple[str, str]] = [
    ("محمود خليل الحصري", "husary"),
    ("محمود الحصري", "husary"),
    ("الحصري", "husary"),
    ("حصري", "husary"),
    ("محمود علي البنا", "banna"),
    ("محمود البنا", "banna"),
    ("البنا", "banna"),
    ("محمد صديق المنشاوي", "minshawi"),
    ("محمد المنشاوي", "minshawi"),
    ("المنشاوي", "minshawi"),
    ("منشاوي", "minshawi"),
    ("عبد الباسط عبد الصمد", "abdulbasit_murattal"),
    ("عبد الباسط", "abdulbasit_murattal"),
    ("عبدالصمد", "abdulbasit_murattal"),
    ("مصطفى إسماعيل", "mustafa_ismail"),
    ("مصطفى اسماعيل", "mustafa_ismail"),
    ("مصطفى اسماعيل", "mustafa_ismail"),
    ("أحمد نعينع", "ahmad_naina"),
    ("احمد نعينع", "ahmad_naina"),
    ("نعينع", "ahmad_naina"),
    ("مشاري العفاسي", "afasy"),
    ("العفاسي", "afasy"),
    ("عفاسي", "afasy"),
    ("مشاري", "afasy"),
    ("ماهر المعيقلي", "maher_muaiqly"),
    ("المعيقلي", "maher_muaiqly"),
    ("ماهر", "maher_muaiqly"),
    ("عبد الرحمن السديس", "sudais"),
    ("عبدالرحمن السديس", "sudais"),
    ("السديس", "sudais"),
    ("سعود الشريم", "shuraym"),
    ("الشريم", "shuraym"),
    ("فارس عباد", "fares_abbad"),
    ("ياسر الدوسري", "yasser_dosari"),
    ("الدوسري", "yasser_dosari"),
    ("ياسر", "yasser_dosari"),
    ("هاني الرفاعي", "hani_rifai"),
    ("الرفاعي", "hani_rifai"),
    ("محمد أيوب", "muhammad_ayyoub"),
    ("أيوب", "muhammad_ayyoub"),
    ("أبو بكر الشاطري", "shatri"),
    ("ابو بكر الشاطري", "shatri"),
    ("الشاطري", "shatri"),
    ("ناصر القطامي", "nasser_qatami"),
    ("القطامي", "nasser_qatami"),
    ("إدريس أبكر", "idrees_abkar"),
    ("ادريس ابكر", "idrees_abkar"),
    ("أبكر", "idrees_abkar"),
    ("عبد الله بصفر", "abdullah_basfar"),
    ("بصفر", "abdullah_basfar"),
    ("محمد رفعت", "muhammad_refaat"),
    ("الشيخ محمد رفعت", "muhammad_refaat"),
    ("رفعت", "muhammad_refaat"),
    ("محمد محمود الطبلاوي", "tablawi"),
    ("محمد الطبلاوي", "tablawi"),
    ("الطبلاوي", "tablawi"),
    ("محمد جبريل", "muhammad_jibreel"),
    ("جبريل", "muhammad_jibreel"),
    ("محمد عبدالكريم", "muhammad_abdulkareem"),
    ("عبدالكريم", "muhammad_abdulkareem"),
    ("محمد عبدالحكيم سعيد العبدالله", "muhammad_abdullah_bazzi"),
    ("محمد عبدالحكيم", "muhammad_abdullah_bazzi"),
    ("عبدالحكيم سعيد", "muhammad_abdullah_bazzi"),
    ("علي بن عبدالرحمن الحذيفي", "ali_hudhaifi"),
    ("علي الحذيفي", "ali_hudhaifi"),
    ("الحذيفي", "ali_hudhaifi"),
    ("إبراهيم الأخضر", "ibrahim_akhdar"),
    ("ابراهيم الاخضر", "ibrahim_akhdar"),
    ("عبدالله خياط", "abdullah_khayyat"),
    ("عبد الله خياط", "abdullah_khayyat"),
    ("خياط", "abdullah_khayyat"),
    ("علي جابر", "ali_jaber"),
    ("عبدالبارئ محمد", "abdulbari_muhammad"),
    ("عبد البارئ محمد", "abdulbari_muhammad"),
    ("عبدالباري محمد", "abdulbari_muhammad"),
    ("مصطفى اللاهوني", "mustafa_lahouni"),
    ("اللاهوني", "mustafa_lahouni"),
    ("أحمد عامر", "ahmad_amer"),
    ("احمد عامر", "ahmad_amer"),
    ("علي حجاج السويسي", "ali_souissi"),
    ("علي حجاج", "ali_souissi"),
    ("السويسي", "ali_souissi"),
    ("عبدالرشيد صوفي", "abdulrasheed_sufi_hafs"),
    ("عبد الرشيد صوفي", "abdulrasheed_sufi_hafs"),
    ("عبدالرشيد", "abdulrasheed_sufi_hafs"),
    ("محمود الشيمي", "mahmoud_sheimy"),
    ("الشيمي", "mahmoud_sheimy"),
    ("محمد رشاد الشريف", "muhammad_shareef"),
    ("رشاد الشريف", "muhammad_shareef"),
    ("محمد خليل القارئ", "muhammad_khalil"),
    ("خليل القارئ", "muhammad_khalil"),
    ("عماد زهير حافظ", "imad_hafez"),
    ("عماد حافظ", "imad_hafez"),
    ("عبدالودود حنيف", "abdulwadood_haneef"),
    ("أحمد عيسى المعصراوي", "ahmad_masarawi"),
    ("أحمد المعصراوي", "ahmad_masarawi"),
    ("المعصراوي", "ahmad_masarawi"),
    ("صابر عبدالحكم", "saber_abdulhakam_1"),
    ("الزين محمد أحمد", "zain_ahmad"),
    ("سيد رمضان", "sayed_ramadan"),
    ("شعبان الصياد", "shaban_sayyad"),
    ("الحسيني العزازي", "husayni_azazi"),
    ("العزازي", "husayni_azazi"),
]

# نُرتّب الألقاب من الأطول إلى الأقصر داخل كل مجموعة
_COMBINED_ALIASES = sorted(
    [(_compact(phrase), slug) for phrase, slug in _COMBINED_RAW],
    key=lambda item: len(item[0]),
    reverse=True,
)
_BASE_ALIASES = sorted(
    [(_compact(phrase), slug) for phrase, slug in _BASE_RAW],
    key=lambda item: len(item[0]),
    reverse=True,
)


def match_reciter_alias(query: str | None) -> str | None:
    """يطابق اسم قارئ مكتوب بالعربية ويرجع الـ slug المناسب."""
    compact = _compact(query)
    if not compact:
        return None
    for phrase, slug in _COMBINED_ALIASES:
        if phrase and phrase in compact:
            return slug
    for phrase, slug in _BASE_ALIASES:
        if phrase and phrase in compact:
            return slug
    return None


def _digits_only(text: str) -> str:
    return re.sub(r"\D", "", normalize_ar(text))


def find_surah(value) -> SurahInfo | None:
    """يرجع السورة من رقمها أو اسمها العربي."""
    if isinstance(value, int):
        return SURAH_BY_NUMBER.get(value)
    raw = str(value or "").strip()
    if not raw:
        return None
    norm = normalize_ar(raw)
    if norm.isdigit():
        return SURAH_BY_NUMBER.get(int(norm))
    # "سورة النساء" أو "سوره النساء" أو "سورة 4" أو "سورة رقم 4"
    body = norm
    for prefix in ("سوره ", "سوره", "سور ", "سور"):
        if body.startswith(prefix):
            body = body[len(prefix):].strip()
            break
    if body.startswith("رقم "):
        body = body[4:].strip()
    if body.isdigit():
        return SURAH_BY_NUMBER.get(int(body))
    # "4" داخل نص مختلط مثل "سورة النساء 4"
    digits = _digits_only(body)
    if digits and len(digits) <= 3 and not re.search(r"[؀-ۿ]", body):
        return SURAH_BY_NUMBER.get(int(digits))
    compact_body = body.replace(" ", "")
    for info in SURAHS:
        nname = normalize_ar(info.name)
        if not nname:
            continue
        if body == nname or compact_body == nname.replace(" ", ""):
            return info
    # اسم مذكور داخل عبارة أطول
    for info in sorted(SURAHS, key=lambda s: len(s.name), reverse=True):
        nname = normalize_ar(info.name)
        if not nname:
            continue
        if re.search(rf"(?:^|\s){re.escape(nname)}(?:\s|$)", body):
            return info
    return None


def _extract_surah_from_text(norm_text: str) -> SurahInfo | None:
    # رقم بعد كلمة سورة
    m = re.search(r"سوره\s+(\d{1,3})", norm_text)
    if m:
        info = SURAH_BY_NUMBER.get(int(m.group(1)))
        if info:
            return info
    padded = f" {norm_text} "
    for info in sorted(SURAHS, key=lambda s: len(s.name), reverse=True):
        nname = normalize_ar(info.name)
        if not nname:
            continue
        if f" {nname} " in padded:
            return info
    return None


async def find_reciter(
    session: AsyncSession,
    query: str | None = None,
    *,
    db_user=None,
) -> Reciter | None:
    """يرجع القارئ المطلوب، أو آخر قارئ استخدمه المستخدم، أو الافتراضي."""
    reciters = (
        await session.execute(
            select(Reciter).where(Reciter.is_active.is_(True)).order_by(Reciter.sort_order, Reciter.id)
        )
    ).scalars().all()
    if not reciters:
        return None
    by_slug = {r.slug: r for r in reciters}

    if query is not None and str(query).strip():
        q = str(query).strip()
        if q in by_slug:
            return by_slug[q]
        slug = match_reciter_alias(q)
        if slug and slug in by_slug:
            return by_slug[slug]
        qn = normalize_ar(q)
        qc = qn.replace(" ", "")
        generic = {"قاري", "القاري", "شيخ", "الشيخ", "سوره", "تلاوه", "صوت"}
        tokens = [t for t in qn.split() if len(t) >= 3 and t not in generic]
        best: Reciter | None = None
        best_score = 0
        for r in reciters:
            name_norm = f"{normalize_ar(r.name_ar)} {normalize_ar(r.name_en)}"
            name_compact = name_norm.replace(" ", "")
            if qc and (qc in name_compact or (len(qn) >= 3 and qn in name_norm)):
                score = 100
            elif tokens:
                score = sum(1 for t in tokens if t in name_norm or t in name_compact)
                if score < max(1, (len(tokens) + 1) // 2):
                    continue
            else:
                continue
            if score > best_score:
                best, best_score = r, score
        return best

    # القارئ الافتراضي عند عدم ذكر قارئ هو الشيخ المنشاوي دائمًا
    if "minshawi" in by_slug:
        return by_slug["minshawi"]
    prefs = db_user.settings_json if db_user is not None and isinstance(db_user.settings_json, dict) else {}
    last_id = prefs.get("last_reciter_id")
    if last_id is not None:
        for r in reciters:
            if r.id == last_id:
                return r
    return reciters[0]


RECITER_HINT = "الحصري، المنشاوي، عبد الباسط، البنا، مصطفى إسماعيل، نعينع، محمد رفعت، الطبلاوي، الحذيفي، عبدالله خياط، علي جابر، محمد جبريل، عبدالبارئ محمد، عبدالرشيد صوفي، المعصراوي، العفاسي، المعيقلي، السديس، الشريم"


def _short_reciters_hint() -> str:
    return RECITER_HINT


def _parse_direct_reciter(norm_text: str) -> str | None:
    compact = norm_text.replace(" ", "")
    for phrase, slug in _COMBINED_ALIASES + _BASE_ALIASES:
        if phrase and phrase in compact:
            return slug
    m = re.search(r"(?:بصوت|للشيخ|للقارئ|القارئ|الشيخ)\s+(.+)$", norm_text)
    if m:
        words = m.group(1).split()
        if words:
            return " ".join(words[:4])
    return None


def parse_direct_action(text: str | None) -> dict | None:
    """يحوّل طلبًا مباشرًا مثل «آت سورة النساء بصوت الحصري» إلى إجراء منفَّذ."""
    norm = normalize_ar(text)
    if not norm:
        return None
    tokens = norm.split()
    # أسئلة/طلبات الآيات والتفسير تذهب للمساعد لا لتشغيل السورة
    blockers = {
        "ايه", "ايات", "تفسير", "معني", "معلومات", "فضائل", "قصه", "سبب",
        "اذكر", "اشرح", "لماذا", "متي", "كم", "عدد", "قيمه", "قيم", "حديث",
        "حديثا", "احاديث", "سيره", "فتوي", "حكم",
    }
    if any(t in blockers for t in tokens):
        return None
    surah = _extract_surah_from_text(norm)
    if surah is None:
        return None
    intent_words = {
        "هات", "هاتلي", "جيب", "جيبي", "جيبلي", "ات", "اتي", "ايت", "شغل",
        "شغلي", "سمعني", "اسمعني", "ابعت", "ابعتها", "ارسل", "نزل", "نزلها",
        "حمل", "حمله", "افتح", "استمع", "اسمع", "سماع", "تلاوه", "صوت",
        "play", "عايز", "عاوز", "اريد", "ابي", "نفسي", "ممكن",
    }
    has_intent = any(t in intent_words for t in tokens) or any(
        p in norm for p in ("بصوت", "تلاوه", "للشيخ", "للقارئ")
    )
    if not has_intent:
        # طلب مباشر بذكر اسم السورة فقط، مثل: «سورة الفاتحة»
        nname = normalize_ar(surah.name)
        raw = re.sub(r"\s+", " ", norm).strip()
        bare_forms = {
            f"سوره {nname}",
            f"سوره {surah.number}",
            nname,
        }
        has_intent = raw in bare_forms
    if not has_intent:
        return None
    reciter = _parse_direct_reciter(norm)
    return {
        "name": "send_surah_recitation",
        "args": {"surah": surah.number, "reciter": reciter},
    }


# ---------------------------------------------------------------------------
# إعداد الملفات الصوتية الكبيرة
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# إعداد الملفات الصوتية الكبيرة
# ---------------------------------------------------------------------------
#
# تيليجرام لا يقبل من البوت ملفًا أكبر من 50 ميجابايت، وتلاوات السور الطويلة
# (البقرة عند بعض القراء 191 ميجابايت) تتجاوزه، فنضغطها بـffmpeg قبل الإرسال.
# ffmpeg يُقرأ من الصورة نفسها: Dockerfile يثبّت الحزمة، وبدونها كان كل ضغط
# يفشل ويظهر للمستخدم خطأ عام.

FFMPEG_BIN = "ffmpeg"
FFPROBE_BIN = "ffprobe"
TRANSCODE_TIMEOUT = 600.0
PROBE_TIMEOUT = 60.0
AUDIO_TMP_DIR = Path(tempfile.gettempdir()) / "majlis_audio"
_STALE_TMP_SECONDS = 3600


class AudioPrepError(HttpError):
    """فشل تجهيز الصوت، برسالة عربية صالحة للعرض للمستخدم مباشرة."""


def ffmpeg_ready() -> bool:
    """هل أدوات الضغط موجودة في هذه الصورة؟"""
    return bool(shutil.which(FFMPEG_BIN) and shutil.which(FFPROBE_BIN))


def ffmpeg_version() -> str:
    """نسخة ffmpeg للتسجيل عند الإقلاع (تكشف صورة نُشرت بلا ffmpeg)."""
    try:
        out = subprocess.run(
            [FFMPEG_BIN, "-version"], capture_output=True, text=True, timeout=10
        )
        first = (out.stdout or "").splitlines()
        return first[0] if first else "unknown"
    except Exception:  # noqa: BLE001
        return "غير متاح"


def _free_bytes(path: Path) -> int:
    try:
        stats = os.statvfs(path)
    except OSError:
        return 0
    return stats.f_bavail * stats.f_frsize


def _purge_stale_tmp() -> None:
    """يحذف بقايا عمليات سابقة قُتلت في منتصف الضغط."""
    try:
        cutoff = time.time() - _STALE_TMP_SECONDS
        for leftover in AUDIO_TMP_DIR.glob("*"):
            try:
                if leftover.is_file() and leftover.stat().st_mtime < cutoff:
                    leftover.unlink()
            except OSError:
                continue
    except OSError:
        pass


async def _head_size(url: str) -> int | None:
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.head(url, headers={"User-Agent": "MajlisAlQurraBot/1.0"})
            if resp.status_code >= 400:
                return None
            raw = resp.headers.get("content-length")
            return int(raw) if raw and raw.isdigit() else None
    except Exception:  # noqa: BLE001
        return None


async def _probe_duration(source: str | Path) -> float | None:
    """مدة الملف بالثواني. تعمل على مسار محلي أو على رابط HTTP مباشرة."""
    try:
        proc = await asyncio.create_subprocess_exec(
            FFPROBE_BIN, "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(source),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=PROBE_TIMEOUT)
        if proc.returncode == 0:
            return float(out.decode().strip())
    except Exception:  # noqa: BLE001
        return None
    return None


_MPEG1_BITRATES = [32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
_MPEG2_BITRATES = [16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]
# أقصى حجم نستهدفه: 92% من الحد الآمن، ليبقى هامش لترويسة MP3 وتقريب المعدل
_TARGET_BYTES = int(SAFE_AUDIO_BYTES * 0.92)


def _option_for(target_kbps: int) -> tuple[int, int]:
    """أعلى معدل بتّ مسموح لا يتجاوز المطلوب، مع سرعة العيّنات المناسبة."""
    if target_kbps >= 32:
        allowed = [b for b in _MPEG1_BITRATES if b <= target_kbps]
        return (max(allowed) if allowed else 32), 44100
    allowed = [b for b in _MPEG2_BITRATES if b <= target_kbps]
    return (max(allowed) if allowed else 16), 22050


def pick_mp3_options(duration: float | None) -> tuple[int, int]:
    """يختار معدل بتّ وسرعة عيّنات MP3 مناسبتين لحجم أقل من حد تيليجرام."""
    if duration and duration > 0:
        target_kbps = int(_TARGET_BYTES * 8 / duration / 1000)
    else:
        target_kbps = 48
    return _option_for(target_kbps)


async def _run_ffmpeg(
    src: str | Path,
    out: Path,
    bitrate: int,
    sample_rate: int,
    timeout: float = TRANSCODE_TIMEOUT,
) -> bool:
    """يشغّل ffmpeg مرة واحدة. يقتل العملية عند انتهاء المهلة حتى لا تبقى معلّقة."""
    try:
        if out.exists():
            out.unlink()
    except OSError:
        pass
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            FFMPEG_BIN, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-threads", "1",
            "-i", str(src), "-vn", "-ac", "1", "-ar", str(sample_rate),
            "-b:a", f"{bitrate}k", "-f", "mp3", str(out),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        if proc is not None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:  # noqa: BLE001
                pass
        logger.warning("ffmpeg timed out after %.0fs for %s", timeout, src)
        return False
    except Exception:  # noqa: BLE001
        if proc is not None:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        return False
    if proc.returncode != 0:
        logger.warning("ffmpeg failed (%s): %s", proc.returncode, (err or b"").decode()[:300])
        return False
    return out.exists() and out.stat().st_size > 0


async def _transcode(src: str | Path, out: Path, duration: float | None) -> bool:
    """يضغط الصوت تحت الحد الآمن، ويعيد المحاولة بمعدل أقل إن تجاوزه."""
    bitrate, sample_rate = pick_mp3_options(duration)
    for attempt in range(3):
        if not await _run_ffmpeg(src, out, bitrate, sample_rate):
            return False
        size = out.stat().st_size
        if size <= SAFE_AUDIO_BYTES:
            return True
        if not duration or duration <= 0:
            # بلا مدة معروفة لا يمكن حساب المعدل، فننزل درجة كاملة
            lower = _option_for(bitrate - 1)
            if lower[0] >= bitrate:
                return False
            bitrate, sample_rate = lower
            continue
        # نعيد الحساب من الحجم الفعلي حتى ندخل تحت الحد من المحاولة التالية
        target_kbps = int(bitrate * _TARGET_BYTES / size)
        lower = _option_for(target_kbps)
        if lower[0] >= bitrate:
            return False
        logger.info(
            "audio too big at %sk (%s bytes), retrying at %sk", bitrate, size, lower[0]
        )
        bitrate, sample_rate = lower
    return False


async def _download_audio(url: str, dest: Path) -> None:
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0), follow_redirects=True) as client:
        async with client.stream("GET", url, headers={"User-Agent": "MajlisAlQurraBot/1.0"}) as resp:
            resp.raise_for_status()
            with dest.open("wb") as fh:
                async for chunk in resp.aiter_bytes(1024 * 256):
                    fh.write(chunk)


async def prepare_audio_source(url: str, force_local: bool = False) -> tuple[str | Path, Path | None, bool]:
    """يرجع مصدر الصوت للإرسال، ومسارًا محليًا مؤقتًا للحذف إن جرى ضغط الملف.

    الضغط يجري من الرابط مباشرة (ffmpeg يقرأ HTTP)، فلا نكتب نسخة من الملف
    الأصلي على القرص: أسوأ حالة قسناها 191 ميجابايت صارت 34 ميجابايت ناتجة فقط.
    وإن رفض الخادم البث المباشر ننزّل الملف ثم نضغطه، ونحذف كل شيء في كل مسار.
    """
    size = await _head_size(url)
    if size is not None and size <= SAFE_AUDIO_BYTES and not force_local:
        return url, None, False
    if force_local and size is not None and size <= SAFE_AUDIO_BYTES:
        # تيليجرام عجز عن جلب الرابط: ننزّل النسخة نفسها ونرفعها بلا ضغط
        AUDIO_TMP_DIR.mkdir(parents=True, exist_ok=True)
        _purge_stale_tmp()
        if _free_bytes(AUDIO_TMP_DIR) < size + 8 * 1024 * 1024:
            raise AudioPrepError(
                "المساحة المؤقتة على الخادم لا تكفي لتجهيز هذه التلاوة الآن. "
                "جرّب سورة أقصر أو أعد المحاولة بعد قليل."
            )
        src = AUDIO_TMP_DIR / f"src_{uuid.uuid4().hex}.mp3"
        try:
            await _download_audio(url, src)
        except Exception as exc:  # noqa: BLE001
            try:
                src.unlink()
            except OSError:
                pass
            logger.exception("audio download failed for %s", url)
            raise AudioPrepError(
                "تعذّر تنزيل التلاوة من خادمها الآن. جرّب سورة أخرى أو أعد المحاولة بعد قليل."
            ) from exc
        return src, src, False
    if not ffmpeg_ready():
        logger.error("ffmpeg/ffprobe غير مثبّتين في الصورة: لا يمكن ضغط التلاوات الطويلة.")
        raise AudioPrepError(
            "تعذّر تجهيز التلاوة: أداة الضغط غير متوفرة على الخادم حاليًا. "
            "جرّب سورة أقصر، أو أبلغ المطوّر."
        )
    AUDIO_TMP_DIR.mkdir(parents=True, exist_ok=True)
    _purge_stale_tmp()
    tag = uuid.uuid4().hex
    src = AUDIO_TMP_DIR / f"src_{tag}.mp3"
    out = AUDIO_TMP_DIR / f"out_{tag}.mp3"

    def _cleanup(*paths: Path) -> None:
        for path in paths:
            try:
                path.unlink()
            except OSError:
                pass

    try:
        duration = await _probe_duration(url)
        if await _transcode(url, out, duration):
            return out, out, True
        # الخادم لم يسمح بالبث المباشر: ننزّل ثم نضغط
        needed = (size or 0) + SAFE_AUDIO_BYTES
        if size is not None and _free_bytes(AUDIO_TMP_DIR) < needed:
            raise AudioPrepError(
                "المساحة المؤقتة على الخادم لا تكفي لتجهيز هذه التلاوة الآن. "
                "جرّب سورة أقصر أو أعد المحاولة بعد قليل."
            )
        await _download_audio(url, src)
        if src.stat().st_size <= SAFE_AUDIO_BYTES:
            src.replace(out)
            return out, out, False
        duration = duration or await _probe_duration(src)
        if await _transcode(src, out, duration):
            return out, out, True
        raise AudioPrepError(
            "التلاوة أطول من أن تُرسل على تيليجرام (الحد 50 ميجابايت) حتى بعد الضغط."
        )
    except AudioPrepError:
        _cleanup(src, out)
        raise
    except Exception as exc:  # noqa: BLE001
        _cleanup(src, out)
        logger.exception("audio preparation failed for %s", url)
        raise AudioPrepError(
            "تعذّر تجهيز التلاوة الصوتية، حاول مرة أخرى بعد قليل."
        ) from exc
    finally:
        _cleanup(src)


# أخطاء تيليجرام التي تعني «لم أستطع جلب الملف من الرابط» — الحل: نرفعه بأنفسنا
_URL_FETCH_ERRORS = (
    "failed to get http url content",
    "wrong file identifier",
    "http url specified",
    "wrong remote file identifier",
    "webpage",
    "unsupported url protocol",
    "failed to get url content",
)
# أخطاء تعني تجاوز حد الحجم (تيليجرام يكتبها أحيانًا FILE_TOO_BIG بشرطة سفلية)
_SIZE_ERRORS = (
    "too big",
    "too_big",
    "too large",
    "file_too_big",
    "request entity too large",
    "entity too large",
    "413",
)


def _is_url_fetch_error(detail: str) -> bool:
    return any(marker in detail for marker in _URL_FETCH_ERRORS)


def is_size_error(detail: str) -> bool:
    return any(marker in detail for marker in _SIZE_ERRORS)


async def send_audio_smart(
    message,
    url: str,
    *,
    title: str,
    performer: str,
    caption: str,
    reply_markup=None,
    filename: str | None = None,
) -> tuple[object, Path | None]:
    """يرسل التلاوة من رابطها، وإن عجز تيليجرام عن جلب الرابط ينزّلها ويرفعها من الخادم.

    يرجع (الرسالة المرسلة، مسار الملف المؤقت) — تنظيم الملف على المستدعي عبر
    _cleanup_local. يرفع TelegramBadRequest كما هي لو فشل المسارَان.
    """
    source, local_path, _compressed = await prepare_audio_source(url)
    audio_input = (
        FSInputFile(str(source), filename=filename)
        if isinstance(source, Path)
        else source
    )
    try:
        sent = await message.answer_audio(
            audio=audio_input,
            title=title,
            performer=performer,
            caption=caption,
            reply_markup=reply_markup,
        )
        return sent, local_path
    except TelegramBadRequest as exc:
        detail = str(exc).lower()
        # إما أن تيليجرام لم يستطع جلب الرابط، أو أن مسار الرابط له حد حجم أصغر
        # من حد الرفع المباشر — في الحالتين نرفع الملف بأنفسنا مرة واحدة
        if isinstance(audio_input, FSInputFile) or not (
            _is_url_fetch_error(detail) or is_size_error(detail)
        ):
            raise
        logger.warning(
            "telegram could not fetch audio url (%s); downloading and uploading it instead: %s",
            exc,
            url,
        )
        _cleanup_local(local_path)
        source, local_path, _compressed = await prepare_audio_source(url, force_local=True)
        sent = await message.answer_audio(
            audio=FSInputFile(str(source), filename=filename),
            title=title,
            performer=performer,
            caption=caption,
            reply_markup=reply_markup,
        )
        return sent, local_path


def _cleanup_local(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# تنفيذ الإجراءات
# ---------------------------------------------------------------------------

async def _send_html(message, text: str) -> None:
    limit = 3800
    parts = [text[i:i + limit] for i in range(0, len(text), limit)] or [""]
    for part in parts:
        await message.answer(part)


async def send_surah_recitation(
    message,
    session: AsyncSession,
    db_user,
    surah,
    reciter: str | None = None,
) -> dict:
    info = find_surah(surah)
    if info is None:
        return {
            "ok": False,
            "message": "لم أجد السورة المطلوبة. اكتب اسم السورة أو رقمها (1–114).",
        }
    rec = await find_reciter(session, reciter, db_user=db_user)
    if rec is None:
        return {
            "ok": False,
            "message": f"لم أجد قارئًا بهذا الاسم. المتاح مثل: {_short_reciters_hint()}.",
        }
    if not is_surah_available(rec.slug, info.number):
        return {
            "ok": False,
            "message": (
                f"سورة {info.name} غير متوفرة في إصدار {rec.name_ar}. "
                f"المتاح منه {surah_count(rec.slug)} سورة."
            ),
        }
    try:
        url = await quran_service.resolve_surah_audio(rec, info.number)
    except HttpError as exc:
        return {"ok": False, "message": str(exc)}

    db_user.last_surah = info.number
    prefs = dict(db_user.settings_json or {})
    prefs["last_reciter_id"] = rec.id
    db_user.settings_json = prefs
    await record_event(session, db_user.id, "ai_action", f"listen:{info.number}:{rec.slug}")

    style = "مجوَّد" if rec.style == "mujawwad" else "مرتَّل"
    caption = f"📖 <b>سورة {html.escape(info.name)}</b>\n🎙️ {html.escape(rec.name_ar)} — {style}"
    kb = InlineKeyboardBuilder()
    kb.button(text="❤️ المفضلة", callback_data=f"q:fav:{rec.id}:{info.number}")
    numbers = available_surahs(rec.slug)
    pos = numbers.index(info.number)
    if pos + 1 < len(numbers):
        kb.button(text="⏭️ السورة التالية", callback_data=f"q:play:{rec.id}:{numbers[pos + 1]}")
    if pos > 0:
        kb.button(text="⏮️ السورة السابقة", callback_data=f"q:play:{rec.id}:{numbers[pos - 1]}")
    kb.adjust(2)
    kb.row(
        InlineKeyboardButton(
            text="📜 قائمة السور",
            callback_data=f"q:surahs:{rec.id}:{pos // 12}",
        ),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )

    status_msg = None
    local_path: Path | None = None
    try:
        size = await _head_size(url)
        if size is not None and size > SAFE_AUDIO_BYTES:
            try:
                status_msg = await message.answer(
                    f"⏳ التلاوة كاملة وطويلة الحجم — جارٍ تجهيزها وإرسالها، انتظر لحظات…"
                )
            except Exception:  # noqa: BLE001
                status_msg = None
        _sent, local_path = await send_audio_smart(
            message,
            url,
            title=f"سورة {info.name}",
            performer=rec.name_ar,
            caption=caption,
            reply_markup=kb.as_markup(),
            filename=f"surah_{info.number}_{rec.slug}.mp3",
        )
    except AudioPrepError as exc:
        return {"ok": False, "message": f"{exc}"}
    except Exception as exc:  # noqa: BLE001
        logger.exception("failed to send recitation for %s", url)
        return {"ok": False, "message": f"تعذّر إرسال التلاوة: {exc}"}
    finally:
        _cleanup_local(local_path)
        if status_msg is not None:
            try:
                await status_msg.delete()
            except Exception:  # noqa: BLE001
                pass

    return {
        "ok": True,
        "surah": info.number,
        "surah_name": info.name,
        "reciter": rec.name_ar,
        "reciter_slug": rec.slug,
        "compressed": bool(local_path is not None),
        "message": f"أُرسلت سورة {info.name} بصوت {rec.name_ar}.",
    }


async def send_ayah(
    message,
    session: AsyncSession,
    db_user,
    surah,
    ayah,
    tafsir: bool = True,
) -> dict:
    info = find_surah(surah)
    if info is None:
        return {"ok": False, "message": "لم أجد السورة المطلوبة."}
    try:
        ayah_number = int(ayah)
    except (TypeError, ValueError):
        return {"ok": False, "message": "رقم الآية غير صحيح."}
    if ayah_number < 1 or ayah_number > info.ayahs:
        return {
            "ok": False,
            "message": f"سورة {info.name} عدد آياتها {info.ayahs}، فراجع رقم الآية.",
        }
    try:
        verse = await quran_service.get_ayah(info.number, ayah_number)
    except HttpError as exc:
        return {"ok": False, "message": str(exc)}
    if not verse:
        return {"ok": False, "message": "تعذّر جلب نص الآية حاليًا."}
    text = verse["text"]
    tafsir_text = None
    if tafsir:
        try:
            tafsir_text = await quran_service.get_tafsir(info.number, ayah_number)
        except Exception:  # noqa: BLE001
            tafsir_text = None
    parts = [
        f"📖 <b>سورة {html.escape(info.name)} — الآية {ayah_number}</b>\n",
        f"﴿ {html.escape(text)} ﴾",
    ]
    if tafsir_text:
        parts.append(f"\n📘 <b>تفسير الميسر</b>\n{html.escape(tafsir_text)}")
    await _send_html(message, "\n".join(parts))
    await record_event(session, db_user.id, "ai_action", f"ayah:{info.number}:{ayah_number}")
    return {
        "ok": True,
        "surah": info.number,
        "surah_name": info.name,
        "ayah": ayah_number,
        "message": f"أُرسلت الآية {ayah_number} من سورة {info.name}" + (" مع تفسير الميسر." if tafsir_text else "."),
    }


_HADITH_STOP = {
    "من", "عن", "في", "على", "الي", "ان", "قال", "رسول", "الله", "النبي", "حديث",
    "ابحث", "لي", "هات", "ارسل", "اعطني", "عن", "حديثا", "احاديث", "صحيح", "ما",
    "هو", "هي", "الذي", "التي", "اذا", "عن", "باب", "كتاب", "حديث", "في",
}


async def search_hadiths(
    session: AsyncSession,
    query: str | None,
    *,
    book: str | None = None,
    limit: int = 3,
) -> list[dict]:
    q_norm = normalize_ar(query)
    tokens = [t for t in q_norm.split() if len(t) >= 2 and t not in _HADITH_STOP]
    if not tokens:
        tokens = [t for t in q_norm.split() if t]
    stmt = select(Hadith.id, Hadith.book, Hadith.number, Hadith.text, Hadith.grade, Hadith.source).where(
        Hadith.is_active.is_(True)
    )
    if book and str(book).strip():
        book_like = f"%{str(book).strip()}%"
        stmt = stmt.where(Hadith.book.ilike(book_like))
    rows = (await session.execute(stmt)).all()
    scored: list[tuple[int, dict]] = []
    for row in rows:
        text_norm = normalize_ar(row.text)
        if tokens and not all(t in text_norm for t in tokens):
            continue
        score = len(text_norm)
        if query and (q_norm in text_norm or query.strip() in (row.text or "")):
            score = 0
        item = {
            "id": row.id,
            "book": row.book,
            "number": row.number,
            "text": row.text,
            "grade": row.grade,
            "source": row.source,
        }
        scored.append((score, item))
        if len(scored) >= 60:
            break
    if not tokens:
        scored = []
        for row in rows[:limit]:
            scored.append((0, {
                "id": row.id, "book": row.book, "number": row.number,
                "text": row.text, "grade": row.grade, "source": row.source,
            }))
    scored.sort(key=lambda x: x[0])
    return [item for _, item in scored[:limit]]


async def send_hadith(
    message,
    session: AsyncSession,
    db_user,
    query: str | None = None,
    book: str | None = None,
) -> dict:
    matches = await search_hadiths(session, query, book=book, limit=2)
    if not matches and not query:
        row = (await session.execute(
            select(Hadith).where(Hadith.is_active.is_(True)).order_by(Hadith.id.desc()).limit(1)
        )).scalar_one_or_none()
        if row:
            matches = [{
                "id": row.id, "book": row.book, "number": row.number,
                "text": row.text, "grade": row.grade, "source": row.source,
            }]
    if not matches:
        return {
            "ok": False,
            "message": "لم أجد حديثًا مطابقًا لبحثك. جرّب كلمات أقصر أو اسم الكتاب (مثل: البخاري).",
        }
    h = matches[0]
    header = f"📜 <b>من {html.escape(str(h['book']))}"
    if h.get("number"):
        header += f" — حديث {html.escape(str(h['number']))}"
    header += "</b>"
    body = html.escape(h["text"])
    meta_bits = []
    if h.get("grade"):
        meta_bits.append(f"الدرجة: {html.escape(str(h['grade']))}")
    if h.get("source"):
        meta_bits.append(f"المصدر: {html.escape(str(h['source']))}")
    parts = [header, "", body]
    if meta_bits:
        parts.extend(["", " — ".join(meta_bits)])
    if len(matches) > 1:
        parts.append("\n\n<i>توجد نتائج أخرى مطابقة — اسألني عنها إن أردت.</i>")
    await _send_html(message, "\n".join(parts))
    await record_event(session, db_user.id, "ai_action", f"hadith:{h['id']}")
    return {
        "ok": True,
        "book": h["book"],
        "number": h["number"],
        "message": f"أُرسل حديث من {h['book']}.",
    }


async def send_dhikr(
    message,
    session: AsyncSession,
    db_user,
    category: str | None = None,
) -> dict:
    rows = (
        await session.execute(
            select(Dhikr, DhikrCategory)
            .join(DhikrCategory, Dhikr.category_id == DhikrCategory.id)
            .where(Dhikr.is_active.is_(True), DhikrCategory.is_active.is_(True))
        )
    ).all()
    if not rows:
        return {"ok": False, "message": "لا توجد أذكار متاحة حاليًا."}
    if category and str(category).strip():
        cq = normalize_ar(category)
        cq_compact = cq.replace(" ", "")
        filtered = [
            (d, c) for d, c in rows
            if cq in normalize_ar(c.title) or cq_compact in normalize_ar(c.title).replace(" ", "")
            or cq in normalize_ar(c.key) or cq in normalize_ar(c.description)
        ]
        if filtered:
            rows = filtered
    dhikr, cat = random.choice(rows)
    text = f"📿 <b>{html.escape(cat.title)}</b>\n\n{html.escape(dhikr.text)}"
    if dhikr.repeat_count and dhikr.repeat_count > 1:
        text += f"\n\n🔁 <b>التكرار:</b> {dhikr.repeat_count} مرات"
    if dhikr.source:
        text += f"\n📚 {html.escape(dhikr.source)}"
    await _send_html(message, text)
    await record_event(session, db_user.id, "ai_action", f"dhikr:{dhikr.id}")
    return {"ok": True, "category": cat.title, "message": f"أُرسل ذكر من {cat.title}."}


async def send_exam(message, session, db_user, args: dict | None = None) -> dict:
    """أداة المساعد الذكي: تسليم امتحان من المكتبة بنفس قواعد منع التكرار."""
    from bot.services import exam_library

    args = args if isinstance(args, dict) else {}
    intent = exam_library.intent_from_args(
        args.get("subject"), args.get("scope"), args.get("difficulty")
    )
    if intent is None:
        return {"ok": False, "message": "مش عارف المادة. اسأل الطالب عن المادة المطلوبة."}
    result = await exam_library.handle_request(
        session, db_user.id, intent.raw, subject=intent.subject,
        difficulty=intent.difficulty, scope=intent.scope, ordinal=intent.ordinal,
    )
    if result is None:
        return {"ok": False, "message": "تعذّر فهم طلب الامتحان."}
    action = result.get("action")
    if action == "sent":
        exam = result["exam"]
        await message.reply(exam_library.format_exam(exam), allow_sending_without_reply=True)
        return {"ok": True, "message": f"أرسلت للطالب امتحان {exam_library.subject_name(exam.subject)}."}
    if action == "already":
        text = exam_library.already_message(result["intent"].subject)
        await message.reply(text, allow_sending_without_reply=True)
        return {"ok": True, "message": "الطالب استلم امتحان هذه المادة من قبل، فأُبلغ بذلك."}
    intent_out = result.get("intent")
    text = (
        exam_library.unavailable_message(intent_out)
        if intent_out is not None
        else "الامتحان المطلوب غير متوفر حاليًا."
    )
    await message.reply(text, allow_sending_without_reply=True)
    return {"ok": True, "message": "الامتحان المطلوب غير متوفر، وسُجّل الطلب."}


AI_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "send_surah_recitation",
            "description": (
                "يرسل للمستخدم تلاوة سورة كاملة بصوت قارئ محدد. استخدمها فورًا عندما يطلب "
                "المستخدم سماع أو جلب سورة بصوت قارئ (مثل: «هات سورة النساء بصوت الحصري»)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "surah": {
                        "type": "string",
                        "description": "اسم السورة بالعربية أو رقمها من 1 إلى 114، مثل «النساء» أو «4».",
                    },
                    "reciter": {
                        "type": "string",
                        "description": (
                            "اسم القارئ، مثل: الحصري، المنشاوي، عبد الباسط، البنا، مصطفى إسماعيل، "
                            "نعينع، العفاسي، المعيقلي، السديس، الشريم. اتركه فارغًا ليُختار المنشاوي افتراضيًا."
                        ),
                    },
                },
                "required": ["surah"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_ayah",
            "description": "يرسل آية قرآنية محددة مع تفسير الميسر إن طُلب.",
            "parameters": {
                "type": "object",
                "properties": {
                    "surah": {"type": "string", "description": "اسم السورة أو رقمها."},
                    "ayah": {"type": "integer", "description": "رقم الآية داخل السورة."},
                    "tafsir": {"type": "boolean", "description": "أرفق تفسير الميسر (افتراضيًا true)."},
                },
                "required": ["surah", "ayah"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_hadith",
            "description": "يبحث في مكتبة الأحاديث (جامع الكتب التسعة) ويرسل أقرب حديث مطابق.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "كلمات للبحث في نص الحديث."},
                    "book": {"type": "string", "description": "اسم الكتاب اختياريًا، مثل: البخاري، مسلم."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_dhikr",
            "description": "يرسل ذكرًا من أذكار البوت، مع اختيار الفئة اختياريًا (أذكار الصباح، المساء...).",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "اسم فئة الأذكار اختياريًا."},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_exam",
            "description": (
                "يرسل للطالب امتحانًا من مكتبة الامتحانات حسب المادة والنطاق والمستوى. "
                "استخدمها فورًا إذا طلب المستخدم امتحانًا أو اختبارًا في مادة دراسية."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "subject": {
                        "type": "string",
                        "description": "المادة: عربي، انجليزي، رياضيات، تاريخ، فيزياء، كيمياء، أحياء، علوم.",
                    },
                    "scope": {
                        "type": "string",
                        "description": "النطاق: درس أو فصل أو وحدة أو ترم أو منهج كامل (اتركه فارغًا إن لم يحدد).",
                    },
                    "difficulty": {
                        "type": "string",
                        "description": "المستوى: سهل أو متوسط أو صعب (اتركه فارغًا إن لم يحدد).",
                    },
                },
                "required": ["subject"],
            },
        },
    },
]

async def execute_action(
    name: str,
    args: dict | None,
    session: AsyncSession,
    db_user,
    message,
) -> dict:
    args = args if isinstance(args, dict) else {}
    try:
        if name == "send_surah_recitation":
            return await send_surah_recitation(
                message, session, db_user, args.get("surah"), args.get("reciter")
            )
        if name == "send_ayah":
            return await send_ayah(
                message, session, db_user,
                args.get("surah"), args.get("ayah"), bool(args.get("tafsir", True)),
            )
        if name == "send_hadith":
            return await send_hadith(
                message, session, db_user, args.get("query"), args.get("book")
            )
        if name == "send_dhikr":
            return await send_dhikr(message, session, db_user, args.get("category"))
        if name == "send_exam":
            return await send_exam(message, session, db_user, args)
        return {"ok": False, "message": f"إجراء غير معروف: {name}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"تعذّر تنفيذ الإجراء: {exc}"}
