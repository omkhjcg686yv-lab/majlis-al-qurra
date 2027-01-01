"""مكتبة الامتحانات الذكية: تصنيف، فهم طلب الطالب، اختيار الامتحان، ومنع التكرار.

قواعد ثابتة في هذا الملف:
• الطالب يُعرَّف برقم تيليجرام (User ID) لا باسمه.
• امتحان واحد لكل مادة لكل طالب، ويُسجَّل نطاق ما استلمه.
• لا يُرسَل إلا امتحان موجود فعلًا في المكتبة، ولا يُرسَل امتحان بنطاق مخالف
  للطلب (درس/فصل/وحدة/ترم/منهج).
• الطلب غير المتوفر يُسجَّل في exam_requests ليضيفه المالك لاحقًا.
"""
from __future__ import annotations

import html
import logging
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Exam, ExamClaim, ExamRequest
from bot.services.actions_service import normalize_ar

logger = logging.getLogger(__name__)

# ─────────────────────────────── المواد ───────────────────────────────

SUBJECTS: dict[str, dict] = {
    "arabic": {"name": "اللغة العربية", "aliases": ["عربي", "عربى", "العربية", "لغة عربية", "لغة العربية", "arabic"]},
    "english": {"name": "اللغة الإنجليزية", "aliases": ["انجليزي", "انجليزى", "إنجليزي", "الانجليزية", "لغة انجليزية", "english"]},
    "math": {"name": "الرياضيات", "aliases": ["رياضيات", "رياضة", "ماث", "جبر", "هندسة", "تفاضل", "math", "maths"]},
    "history": {"name": "التاريخ", "aliases": ["تاريخ", "history"]},
    "physics": {"name": "الفيزياء", "aliases": ["فيزياء", "فيزيا", "physics"]},
    "chemistry": {"name": "الكيمياء", "aliases": ["كيمياء", "كيميا", "chemistry"]},
    "biology": {"name": "الأحياء", "aliases": ["أحياء", "احياء", "بيولوجي", "biology"]},
    "science": {"name": "العلوم", "aliases": ["علوم", "science"]},
    "programming": {
        "name": "البرمجة",
        "aliases": ["برمجة", "برمجه", "programming", "بايثون", "python", "كود", "coding"],
    },
}

SUBJECT_ORDER: list[str] = [
    "arabic", "english", "math", "history", "physics", "chemistry", "biology", "science", "programming",
]

DIFFICULTY_NAMES: dict[str, str] = {"easy": "سهل", "medium": "متوسط", "hard": "صعب"}
DIFFICULTY_RANK: dict[str, int] = {"easy": 0, "medium": 1, "hard": 2}
SCOPE_NAMES: dict[str, str] = {
    "lesson": "درس",
    "chapter": "فصل",
    "unit": "وحدة",
    "term": "ترم",
    "full": "منهج كامل",
}
SCOPE_RANK: dict[str, int] = {"full": 0, "term": 1, "unit": 2, "chapter": 3, "lesson": 4}

_ORDINAL_M = {
    1: "الأول", 2: "الثاني", 3: "الثالث", 4: "الرابع", 5: "الخامس",
    6: "السادس", 7: "السابع", 8: "الثامن", 9: "التاسع", 10: "العاشر",
}
_ORDINAL_F = {
    1: "الأولى", 2: "الثانية", 3: "الثالثة", 4: "الرابعة", 5: "الخامسة",
    6: "السادسة", 7: "السابعة", 8: "الثامنة", 9: "التاسعة", 10: "العاشرة",
}


def _norm(text: str | None) -> str:
    return normalize_ar(text)


def subject_name(key: str | None) -> str:
    if not key:
        return ""
    return SUBJECTS.get(key, {}).get("name", key)


def difficulty_name(key: str | None) -> str:
    return DIFFICULTY_NAMES.get(key or "", "")


# ─────────────────────────── تطبيع الكلمات ───────────────────────────

_PREFIXES = ("بال", "كال", "فال", "ال", "لل", "ب", "ل", "و")


def _tokens(norm: str) -> set[str]:
    """كلمات النص بعد التطبيع، مع صور منزوعة السابقة (بال/ال/لل...)."""
    out: set[str] = set()
    for tok in norm.split():
        out.add(tok)
        for pre in _PREFIXES:
            if tok.startswith(pre) and len(tok) > len(pre) + 2:
                out.add(tok[len(pre):])
    return out


def _aliases(raw: dict[str, list[str]]) -> dict[str, set[str]]:
    """يقبل قوائم كلمات عربية خام ويحوّلها لصور مطبَّعة."""
    out: dict[str, set[str]] = {}
    for key, words in raw.items():
        out[key] = {_norm(w) for w in words if w}
    return out


_SUBJECT_ALIASES = _aliases({k: v["aliases"] for k, v in SUBJECTS.items()})
_SUBJECT_MULTI = {
    alias
    for aliases in _SUBJECT_ALIASES.values()
    for alias in aliases
    if " " in alias
}

_EXAM_WORDS = {
    _norm(w)
    for w in ("امتحان", "امتحانات", "اختبار", "اختبارات", "كويز", "امتحنه", "exam", "exams", "quiz", "test", "tests")
}

# كلمات تدل على أن الطالب *يطلب* لا يتكلم عن الامتحانات
_INTENT_WORDS = {
    _norm(w)
    for w in (
        "عايز", "عاوز", "عاوزين", "محتاج", "محتاجين", "ممكن", "اريد", "أريد",
        "هات", "هاتلي", "جيب", "جيبلي", "ابعت", "ابعتها", "ارسل", "نفسي",
        "فين", "عندك", "عندكم", "مطلوب", "اطلب", "لو سمحت",
        "want", "need", "send", "give", "please",
    )
}

_DIFF_WORDS = {
    "hard": {_norm(w) for w in ("صعب", "صعبة", "صعب جدا", "جامد", "متقدم", "hard", "advanced", "difficult")},
    "easy": {_norm(w) for w in ("سهل", "سهلة", "بسيط", "easy", "simple")},
    "medium": {_norm(w) for w in ("متوسط", "وسط", "medium", "normal")},
}

_SCOPE_WORDS: dict[str, set[str]] = {
    "lesson": {_norm(w) for w in ("درس", "الدرس", "دروس", "ال دروس", "lesson")},
    "unit": {_norm(w) for w in ("وحدة", "الوحدة", "وحدات", "unit")},
    "chapter": {_norm(w) for w in ("فصل", "الفصل", "فصول", "أبواب", "باب", "chapter")},
    "term": {_norm(w) for w in ("ترم", "الترم", "term", "semester")},
}
_SEMESTER_WORD = _norm("دراسي")
_FULL_WORDS = {_norm(w) for w in ("شامل", "كامل", "كاملة", "كله", "كلها", "المنهج", "منهج", "full", "whole")}

_ORDINALS: dict[str, int] = {}
for _n in range(1, 11):
    for _w in (_ORDINAL_M[_n], _ORDINAL_F[_n]):
        _ORDINALS[_norm(_w)] = _n
    _ORDINALS[str(_n)] = _n
_ORDINALS.update({_norm(w): n for w, n in {
    "اول": 1, "ثاني": 2, "تاني": 2, "ثالث": 3, "تالت": 3, "رابع": 4, "خامس": 5,
    "سادس": 6, "سابع": 7, "ثامن": 8, "تاسع": 9, "عاشر": 10,
}.items()})

# كلمات لا تغيّر معنى الطلب (حروف جر وأدوات)، تُستخدم لتمييز الطلب من الكلام العادي
_FILLER = {
    _norm(w)
    for w in (
        "في", "على", "من", "عن", "إلى", "الى", "يا", "أنا", "انا", "هو", "هي", "ده", "دي",
        "مع", "لو", "سمحت", "لي", "ليا", "عليا", "بليز", "حد", "عنده", "عندي",
        "فيه", "the", "a", "an", "of", "for",
        "to", "me", "my", "please",
    )
}

_ALL_KNOWN = (
    _EXAM_WORDS
    | _INTENT_WORDS
    | _FILLER
    | _FULL_WORDS
    | {w for words in _SCOPE_WORDS.values() for w in words}
    | {w for words in _DIFF_WORDS.values() for w in words}
    | set(_ORDINALS)
    | {w for words in _SUBJECT_ALIASES.values() for w in words}
)


# ─────────────────────────── فهم الطلب ───────────────────────────


@dataclass
class ExamIntent:
    """ما فهمناه من رسالة الطالب."""

    raw: str
    subject: str | None = None
    scope: str | None = None
    scope_label: str | None = None
    ordinal: int | None = None
    difficulty: str | None = None


def detect_subject(norm: str, tokens: set[str]) -> str | None:
    for key in SUBJECT_ORDER:
        aliases = _SUBJECT_ALIASES.get(key, set())
        for alias in aliases:
            if " " in alias:
                if alias in norm:
                    return key
            elif alias in tokens:
                return key
    return None


def detect_difficulty(tokens: set[str]) -> str | None:
    for key, words in _DIFF_WORDS.items():
        if tokens & words:
            return key
    return None


def detect_scope(norm: str, tokens: set[str]) -> tuple[str | None, str | None, int | None]:
    """يرجع (نوع النطاق، وصفه بالعربي، رقمه إن ذُكر)."""
    words = norm.split()
    # «الفصل الدراسي» ترم لا فصل من الكتاب
    if _SEMESTER_WORD in tokens:
        return "term", _label("term", _ordinal_after(words, _SCOPE_WORDS["term"])), _ordinal_after(words, _SCOPE_WORDS["term"])
    for scope in ("lesson", "unit", "chapter", "term"):
        if tokens & _SCOPE_WORDS[scope]:
            ordinal = _ordinal_after(words, _SCOPE_WORDS[scope])
            return scope, _label(scope, ordinal), ordinal
    if tokens & _FULL_WORDS:
        return "full", "المنهج كامل", None
    return None, None, None


def _ordinal_after(words: list[str], scope_words: set[str]) -> int | None:
    for idx, word in enumerate(words):
        base = word
        for pre in _PREFIXES:
            if base.startswith(pre) and len(base) > len(pre) + 2:
                base = base[len(pre):]
                break
        if word in scope_words or base in scope_words:
            for nxt in words[idx + 1: idx + 4]:
                if nxt in _ORDINALS:
                    return _ORDINALS[nxt]
            return None
    return None


def _label(scope: str, ordinal: int | None) -> str:
    if scope == "full":
        return "المنهج كامل"
    if ordinal is None:
        return SCOPE_NAMES.get(scope, "")
    word = _ORDINAL_F[ordinal] if scope == "unit" else _ORDINAL_M[ordinal]
    prefix = {"lesson": "الدرس", "unit": "الوحدة", "chapter": "الفصل", "term": "الترم"}[scope]
    return f"{prefix} {word}"


def _leftover_words(norm: str) -> list[str]:
    """الكلمات التي ليست جزءًا من طلب امتحان (المادة/النطاق/المستوى/صيغة الطلب)."""
    leftover: list[str] = []
    for tok in norm.split():
        if tok.isdigit():
            continue
        variants = {tok}
        for pre in _PREFIXES:
            if tok.startswith(pre) and len(tok) > len(pre) + 2:
                variants.add(tok[len(pre):])
        if variants & _ALL_KNOWN:
            continue
        leftover.append(tok)
    return leftover


def parse_exam_request(text: str | None) -> ExamIntent | None:
    """يحوّل رسالة الطالب إلى طلب امتحان، أو None إن لم تكن طلب امتحان."""
    norm = _norm(text)
    if not norm:
        return None
    tokens = _tokens(norm)
    if not (tokens & _EXAM_WORDS):
        return None
    subject = detect_subject(norm, tokens)
    scope, scope_label, ordinal = detect_scope(norm, tokens)
    difficulty = detect_difficulty(tokens)
    # كلام عن الامتحانات ليس طلبًا: «الامتحان كان صعب» لا يُرسَل لها شيء
    if subject is not None and not (tokens & _INTENT_WORDS) and _leftover_words(norm):
        return None
    if subject is None:
        # بلا مادة صريحة لا بد من صيغة طلب؛ «الامتحان صعب» كلام عادي لا طلب
        if not (tokens & _INTENT_WORDS):
            return None
        if len(norm.split()) > 8:
            return None
        return ExamIntent(
            raw=norm, scope=scope, scope_label=scope_label, ordinal=ordinal, difficulty=difficulty
        )
    return ExamIntent(
        raw=norm, subject=subject, scope=scope, scope_label=scope_label,
        ordinal=ordinal, difficulty=difficulty,
    )


def intent_from_args(
    subject: str | None, scope: str | None = None, difficulty: str | None = None
) -> ExamIntent | None:
    """يبني نيّة طلب من حقول صريحة (أداة المساعد الذكي)، أو None لو المادة غير معروفة."""
    subject_norm = _norm(subject)
    key = detect_subject(subject_norm, _tokens(subject_norm)) if subject_norm else None
    if not key:
        return None
    scope_norm = _norm(scope)
    scope_key, scope_label, ordinal = (
        detect_scope(scope_norm, _tokens(scope_norm)) if scope_norm else (None, None, None)
    )
    difficulty_norm = _norm(difficulty)
    level = detect_difficulty(_tokens(difficulty_norm)) if difficulty_norm else None
    return ExamIntent(
        raw=f"امتحان {subject_name(key)}",
        subject=key,
        scope=scope_key,
        scope_label=scope_label,
        ordinal=ordinal,
        difficulty=level,
    )


# ─────────────────────────── اختيار الامتحان ───────────────────────────


def _label_has_ordinal(label: str | None, ordinal: int) -> bool:
    norm = _norm(label)
    if not norm:
        return False
    words = set(norm.split())
    return bool(words & {_norm(_ORDINAL_M[ordinal]), _norm(_ORDINAL_F[ordinal])}) or str(ordinal) in words


async def _claim_counts(session: AsyncSession, exam_ids: list[int]) -> dict[int, int]:
    """عدد مرات استلام كل امتحان — أساس التوزيع العادل."""
    if not exam_ids:
        return {}
    rows = await session.execute(
        select(ExamClaim.exam_id, func.count(ExamClaim.id))
        .where(ExamClaim.exam_id.in_(exam_ids))
        .group_by(ExamClaim.exam_id)
    )
    return {exam_id: total for exam_id, total in rows.all()}


async def pick_exam(session: AsyncSession, intent: ExamIntent) -> tuple[Exam | None, str | None]:
    """يختار امتحانًا مطابقًا، أو يرجع سبب عدم التوفّر."""
    if not intent.subject:
        return None, "no_subject"
    rows = (
        await session.execute(
            select(Exam).where(Exam.subject == intent.subject, Exam.is_active.is_(True))
        )
    ).scalars().all()
    if not rows:
        return None, "no_subject"
    pool = list(rows)
    if intent.scope:
        pool = [e for e in pool if e.scope == intent.scope]
        if not pool:
            return None, "no_scope"
        if intent.ordinal:
            pool = [e for e in pool if _label_has_ordinal(e.scope_label, intent.ordinal)]
            if not pool:
                return None, "no_scope"
    if intent.difficulty:
        exact = [e for e in pool if e.difficulty == intent.difficulty]
        if exact:
            pool = exact
        else:
            want = DIFFICULTY_RANK.get(intent.difficulty, 1)
            pool = sorted(pool, key=lambda e: (abs(DIFFICULTY_RANK.get(e.difficulty, 1) - want), e.sort_order))
            pool = pool[:1]
    # الأقل استلامًا أولًا: توزيع عادل بين الامتحانات، وبعدها ترتيب ثابت ومتوقّع
    counts = await _claim_counts(session, [exam.id for exam in pool])
    pool = sorted(
        pool,
        key=lambda e: (
            counts.get(e.id, 0),
            SCOPE_RANK.get(e.scope, 9),
            e.sort_order,
            e.slug,
        ),
    )
    return pool[0], None


async def get_claim(session: AsyncSession, user_id: int, subject: str) -> ExamClaim | None:
    return (
        await session.execute(
            select(ExamClaim).where(ExamClaim.user_id == user_id, ExamClaim.subject == subject)
        )
    ).scalar_one_or_none()


async def _record_request(
    session: AsyncSession, user_id: int, text: str, intent: ExamIntent, reason: str | None
) -> None:
    session.add(
        ExamRequest(
            user_id=user_id,
            text=(text or "")[:500],
            subject=intent.subject,
            scope=intent.scope,
            scope_label=intent.scope_label,
            difficulty=intent.difficulty,
            reason=reason,
        )
    )
    await session.flush()


# ─────────────────────────── رسائل الطالب ───────────────────────────


def format_exam(exam: Exam) -> str:
    lines = [f"🎓 <b>{html.escape(exam.title)}</b>", ""]
    lines.append(f"📚 المادة: {html.escape(subject_name(exam.subject))}")
    if exam.scope_label:
        lines.append(f"🎯 النطاق: {html.escape(exam.scope_label)}")
    facts: list[str] = []
    if exam.questions:
        facts.append(f"{exam.questions} سؤال")
    if exam.marks:
        facts.append(f"{exam.marks} درجة")
    if exam.minutes:
        facts.append(f"{exam.minutes} دقيقة")
    if facts:
        lines.append("⏱ " + " · ".join(facts))
    if exam.difficulty:
        lines.append(f"📈 المستوى: {difficulty_name(exam.difficulty)}")
    lines.append("")
    lines.append(f"🔗 {html.escape(exam.url)}")
    lines.append("")
    lines.append("حل الامتحان من اللينك، ولو ظهرتلك النتيجة ابعتها. بالتوفيق 💪")
    return "\n".join(lines)


def already_message(subject: str, first_name: str = "") -> str:
    name = f"{first_name}، " if first_name else ""
    return (
        f"{name}لقد حصلت بالفعل على امتحان {subject_name(subject)} الخاص بك.\n"
        "يسمح لك النظام بامتحان واحد لكل مادة حتى تكون فرصة الامتحانات متاحة لجميع الطلاب."
    )


def unavailable_message(intent: ExamIntent, first_name: str = "") -> str:
    name = f"{first_name}، " if first_name else ""
    scope = f" على {intent.scope_label}" if intent.scope_label else ""
    level = f" مستوى {difficulty_name(intent.difficulty)}" if intent.difficulty else ""
    return (
        f"{name}معلش، امتحان {subject_name(intent.subject)}{scope}{level} مش متوفر في المكتبة حاليًا.\n"
        "سجّلت طلبك، وهيتوفر قريبًا إن شاء الله."
    )


def ask_subject_message() -> str:
    names = " · ".join(subject_name(k) for k in SUBJECT_ORDER)
    return f"تحب امتحان أنهي مادة؟\n{names}"


# ─────────────────────────── التنفيذ ───────────────────────────


async def _claim(
    session: AsyncSession, user_id: int, subject: str, exam: Exam
) -> ExamClaim | None:
    claim = ExamClaim(
        user_id=user_id,
        subject=subject,
        exam_id=exam.id,
        scope=exam.scope,
        scope_label=exam.scope_label or "",
    )
    try:
        async with session.begin_nested():
            session.add(claim)
            await session.flush()
    except IntegrityError:
        # طلبان متزامنان لنفس الطالب: القيد الفريد يمنع الامتحان الثاني
        return None
    return claim


async def handle_request(
    session: AsyncSession, user_id: int, text: str, *, subject: str | None = None,
    difficulty: str | None = None, scope: str | None = None, ordinal: int | None = None,
) -> dict | None:
    """يعالج رسالة الطالب. يرجع None إذا لم تكن طلب امتحان.

    action: sent / already / unavailable / ask_subject
    """
    if subject:
        intent = ExamIntent(
            raw=_norm(text),
            subject=subject,
            difficulty=difficulty,
            scope=scope,
            ordinal=ordinal,
            scope_label=_label(scope, ordinal) if scope else None,
        )
    else:
        intent = parse_exam_request(text)
        if intent is None:
            return None
        if intent.subject is None:
            return {"action": "ask_subject", "intent": intent}

    existing = await get_claim(session, user_id, intent.subject or "")
    if existing is not None:
        exam = await session.get(Exam, existing.exam_id)
        return {"action": "already", "intent": intent, "exam": exam}

    exam, reason = await pick_exam(session, intent)
    if exam is None:
        await _record_request(session, user_id, text, intent, reason)
        return {"action": "unavailable", "intent": intent, "reason": reason}

    claim = await _claim(session, user_id, intent.subject or "", exam)
    if claim is None:
        return {"action": "already", "intent": intent, "exam": exam}
    return {"action": "sent", "intent": intent, "exam": exam}


# ─────────────────────────── المكتبة: بذرة وإحصاء ───────────────────────────

SEED_EXAMS: list[dict] = [
    {
        "slug": "math-comprehensive-50",
        "subject": "math",
        "title": "امتحان شامل — ٥٠ سؤالًا اختيار من متعدد",
        "url": "https://omkhjcg686yv-lab.github.io/majlis-exam-50/index.html",
        "scope": "full",
        "scope_label": "المنهج كامل — جبر وهندسة",
        "difficulty": "medium",
        "questions": 50,
        "question_type": "اختيار من متعدد",
        "sort_order": 10,
    },
    {
        "slug": "math-algebra-geometry-hard",
        "subject": "math",
        "title": "امتحان المستوى الثاني — جبر وهندسة",
        "url": "https://omkhjcg686yv-lab.github.io/majlis-exam-50/exam-hard.html",
        "scope": "full",
        "scope_label": "المنهج كامل — جبر وهندسة (مستوى متقدم)",
        "difficulty": "hard",
        "questions": 50,
        "marks": 50,
        "minutes": 90,
        "question_type": "اختيار من متعدد",
        "sort_order": 20,
    },
    {
        "slug": "arabic-t2-term1",
        "subject": "arabic",
        "title": "امتحان اللغة العربية — تانية بكالوريا",
        "url": "https://omkhjcg686yv-lab.github.io/majlis-exam-50/arabic-exam-t2.html",
        "scope": "term",
        "scope_label": "الترم الأول",
        "term": "1",
        "difficulty": "medium",
        "questions": 40,
        "marks": 60,
        "minutes": 180,
        "question_type": "اختيار من متعدد",
        "sort_order": 30,
    },
    {
        "slug": "history-t2-units1-2",
        "subject": "history",
        "title": "امتحان التاريخ — تانية بكالوريا",
        "url": "https://omkhjcg686yv-lab.github.io/majlis-exam-50/history-exam-t2.html",
        "scope": "unit",
        "scope_label": "الوحدتان الأولى والثانية (التاريخ الوطني)",
        "term": "1",
        "difficulty": "medium",
        "questions": 44,
        "minutes": 180,
        "question_type": "اختيار من متعدد + مقالي",
        "sort_order": 40,
    },
    {
        "slug": "physics-ch1-hard",
        "subject": "physics",
        "title": "امتحان الفيزياء — الفصل الأول · مستوى متقدم",
        "url": "https://omkhjcg686yv-lab.github.io/majlis-exam-50/physics-ch1-hard.html",
        "scope": "chapter",
        "scope_label": "الفصل الأول (الدروس ١-١ إلى ١-١٢)",
        "unit": "الفصل الأول — الميكانيكا",
        "difficulty": "hard",
        "questions": 30,
        "marks": 30,
        "minutes": 90,
        "question_type": "اختيار من متعدد",
        "sort_order": 50,
    },
    {
        "slug": "physics-ch1-2-daily",
        "subject": "physics",
        "title": "امتحان الفيزياء — تانية بكالوريا",
        "url": "https://omkhjcg686yv-lab.github.io/majlis-exam-50/physics-exam-daily.html",
        "scope": "chapter",
        "scope_label": "الفصل الأول والثاني (الميكانيكا والموجات)",
        "difficulty": "medium",
        "questions": 30,
        "marks": 30,
        "minutes": 90,
        "question_type": "اختيار من متعدد",
        "sort_order": 60,
    },
    {
        "slug": "english-advanced-30",
        "subject": "english",
        "title": "ULTIMATE ENGLISH EXAM — ADVANCED EDITION 2027",
        "url": "https://omkhjcg686yv-lab.github.io/majlis-exam-50/ultimate-english-exam.html",
        "scope": "full",
        "scope_label": "المنهج كامل — مستوى متقدم",
        "difficulty": "hard",
        "questions": 30,
        "marks": 30,
        "minutes": 180,
        "question_type": "اختيار من متعدد",
        "sort_order": 70,
    },
]


async def seed_exams(session: AsyncSession) -> int:
    """يضيف امتحانات المستودع الناقصة فقط (لا يمسّ ما أضافه المالك)."""
    have = set((await session.execute(select(Exam.slug))).scalars().all())
    added = 0
    for row in SEED_EXAMS:
        if row["slug"] in have:
            continue
        session.add(Exam(**row))
        added += 1
    if added:
        await session.flush()
        logger.info("exam library seeded: %s", added)
    return added


async def library_summary(session: AsyncSession) -> dict:
    total = (await session.execute(select(func.count(Exam.id)))).scalar_one()
    active = (
        await session.execute(select(func.count(Exam.id)).where(Exam.is_active.is_(True)))
    ).scalar_one()
    by_subject = (
        await session.execute(
            select(Exam.subject, func.count(Exam.id))
            .where(Exam.is_active.is_(True))
            .group_by(Exam.subject)
        )
    ).all()
    claims = (await session.execute(select(func.count(ExamClaim.id)))).scalar_one()
    students = (await session.execute(select(func.count(func.distinct(ExamClaim.user_id))))).scalar_one()
    open_requests = (
        await session.execute(
            select(func.count(ExamRequest.id)).where(ExamRequest.status == "open")
        )
    ).scalar_one()
    return {
        "total": total,
        "active": active,
        "by_subject": {row[0]: row[1] for row in by_subject},
        "claims": claims,
        "students": students,
        "open_requests": open_requests,
    }
