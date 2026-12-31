"""لوحة المالك لمكتبة الامتحانات: إضافة، حذف، مين استلم إيه، وإعادة ضبط طالب.

اللوحة للمالك وحده: كل إجراء يمرّ على guard بصلاحية exams.manage، وهي صلاحية
لا يملكها أي دور آخر في ROLE_PERMISSIONS — فلا يكفي أن يقول أحد إنه مسؤول.
"""
from __future__ import annotations

import html
import re
import time
from datetime import timezone

import httpx
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Exam, ExamClaim, ExamRequest, User
from bot.handlers.admin.common import guard
from bot.security.audit import log_admin_action
from bot.services import exam_library
from bot.services.exam_library import (
    DIFFICULTY_NAMES,
    SCOPE_NAMES,
    SUBJECTS,
    SUBJECT_ORDER,
    difficulty_name,
    subject_name,
)

router = Router(name="admin_exams")

PERMISSION = "exams.manage"

ADD_TEMPLATE = (
    "ابعت بيانات الامتحان في رسالة واحدة، الحقول بينها علامة |\n\n"
    "<b>العنوان | الرابط | النطاق | عدد الأسئلة | الدرجة | الدقائق</b>\n\n"
    "العنوان والرابط مطلوبان، والباقي اختياري. مثال:\n"
    "<code>امتحان الفيزياء — الفصل الثاني | https://example.com/exam.html | الفصل الثاني | 30 | 30 | 90</code>"
)


class ExamAdminStates(StatesGroup):
    add = State()
    reset = State()


def _back(target: str = "adm:exams") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🔙 رجوع", callback_data=target)
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    kb.adjust(2)
    return kb.as_markup()


def _home_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ إضافة امتحان", callback_data="adm:exa:add")
    kb.button(text="🗑️ حذف امتحان", callback_data="adm:exa:del")
    kb.button(text="📥 مين استلم إيه", callback_data="adm:exa:who")
    kb.button(text="♻️ إعادة ضبط طالب", callback_data="adm:exa:reset")
    kb.button(text="📝 طلبات غير متوفرة", callback_data="adm:exa:req")
    kb.adjust(2)
    kb.row(
        InlineKeyboardButton(text="🔙 لوحة المالك", callback_data="adm:home"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    return kb.as_markup()


def _subject_buttons(prefix: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key in SUBJECT_ORDER:
        kb.button(text=SUBJECTS[key]["name"], callback_data=f"{prefix}:{key}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:exams"))
    return kb.as_markup()


def _scope_buttons() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key in ("full", "term", "unit", "chapter", "lesson"):
        kb.button(text=SCOPE_NAMES[key], callback_data=f"adm:exa:sc:{key}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:exa:add"))
    return kb.as_markup()


def _difficulty_buttons() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, name in DIFFICULTY_NAMES.items():
        kb.button(text=name, callback_data=f"adm:exa:df:{key}")
    kb.adjust(3)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:exa:add"))
    return kb.as_markup()


@router.callback_query(F.data == "adm:exams")
async def exams_home(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    await callback.answer()
    summary = await exam_library.library_summary(session)
    lines = ["🎓 <b>مكتبة الامتحانات</b>\n"]
    lines.append(f"إجمالي الامتحانات: <b>{summary['total']}</b> · المفعّل: {summary['active']}")
    if summary["by_subject"]:
        lines.append("\n<b>لكل مادة</b>")
        for key in SUBJECT_ORDER:
            count = summary["by_subject"].get(key, 0)
            if count:
                lines.append(f"• {subject_name(key)}: {count}")
    lines.append(
        f"\n👥 طلبة استلموا: <b>{summary['students']}</b> · امتحانات مُسلَّمة: {summary['claims']}"
    )
    if summary["open_requests"]:
        lines.append(f"📝 طلبات غير متوفرة: {summary['open_requests']}")
    await callback.message.edit_text("\n".join(lines), reply_markup=_home_kb())


# ─────────────────────────────── إضافة ───────────────────────────────


@router.callback_query(F.data == "adm:exa:add")
async def add_start(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    await callback.answer()
    await state.clear()
    await callback.message.edit_text(
        "➕ <b>امتحان جديد</b>\n\nاختر المادة:", reply_markup=_subject_buttons("adm:exa:sub")
    )


@router.callback_query(F.data.startswith("adm:exa:sub:"))
async def add_subject(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    await callback.answer()
    subject = callback.data.split(":", 3)[3]
    await state.update_data(subject=subject)
    await callback.message.edit_text(
        f"المادة: <b>{subject_name(subject)}</b>\n\nاختر نطاق الامتحان:",
        reply_markup=_scope_buttons(),
    )


@router.callback_query(F.data.startswith("adm:exa:sc:"))
async def add_scope(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    await callback.answer()
    scope = callback.data.split(":", 3)[3]
    await state.update_data(scope=scope)
    data = await state.get_data()
    await callback.message.edit_text(
        f"المادة: <b>{subject_name(data.get('subject'))}</b> · النطاق: <b>{SCOPE_NAMES.get(scope, scope)}</b>"
        "\n\nاختر مستوى الصعوبة:",
        reply_markup=_difficulty_buttons(),
    )


@router.callback_query(F.data.startswith("adm:exa:df:"))
async def add_difficulty(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    await callback.answer()
    difficulty = callback.data.split(":", 3)[3]
    await state.update_data(difficulty=difficulty)
    data = await state.get_data()
    await state.set_state(ExamAdminStates.add)
    await callback.message.edit_text(
        f"المادة: <b>{subject_name(data.get('subject'))}</b> · النطاق: "
        f"<b>{SCOPE_NAMES.get(data.get('scope'), '')}</b> · المستوى: "
        f"<b>{difficulty_name(difficulty)}</b>\n\n{ADD_TEMPLATE}",
        reply_markup=_back("adm:exams"),
    )


def _parse_exam_line(text: str) -> tuple[dict | None, str]:
    """يفهم سطر الإضافة المرن: العنوان | الرابط | النطاق | الأسئلة | الدرجة | الدقائق."""
    parts = [p.strip() for p in re.split(r"[|｜]", text or "") if p.strip()]
    if len(parts) < 2:
        return None, "لازم العنوان والرابط على الأقل، بينهم علامة |"
    title = parts[0][:200]
    url = ""
    rest: list[str] = []
    for part in parts[1:]:
        if not url and re.match(r"^https?://", part):
            url = part[:500]
        else:
            rest.append(part)
    if not url:
        return None, "مفيش رابط يبدأ بـ http أو https"
    numbers: list[int] = []
    scope_label = ""
    for part in rest:
        digits = re.sub(r"[^\d]", "", part.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
        if digits and len(digits) <= 6 and re.fullmatch(r"[\d\s]+", part.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))):
            numbers.append(int(digits))
        elif not scope_label:
            scope_label = part[:160]
    out = {
        "title": title,
        "url": url,
        "scope_label": scope_label,
        "questions": numbers[0] if len(numbers) > 0 else 0,
        "marks": numbers[1] if len(numbers) > 1 else 0,
        "minutes": numbers[2] if len(numbers) > 2 else 0,
    }
    return out, ""


async def _url_ok(url: str) -> bool:
    """لا نضيف رابطًا ميتًا: الطالب هيستلمه، فلا بد أن يفتح فعلًا."""
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            async with client.stream(
                "GET", url, headers={"User-Agent": "Mozilla/5.0 (majlis-exam-check)"}
            ) as response:
                return response.status_code < 400
    except Exception:  # noqa: BLE001
        return False


@router.message(ExamAdminStates.add, F.text)
async def add_save(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await guard(message, session, PERMISSION):
        return
    data = await state.get_data()
    parsed, error = _parse_exam_line(message.text or "")
    if parsed is None:
        await message.answer(f"⚠️ {error}\n\n{ADD_TEMPLATE}")
        return
    await message.bot.send_chat_action(message.chat.id, "typing")
    if not await _url_ok(parsed["url"]):
        await message.answer(
            "⚠️ الرابط مش فاتح دلوقتي، فالامتحان ماتضافش. راجع اللينك وابعته تاني."
        )
        return
    subject = data.get("subject") or "other"
    exam = Exam(
        slug=f"manual-{subject}-{int(time.time())}",
        subject=subject,
        title=parsed["title"],
        url=parsed["url"],
        scope=data.get("scope") or "full",
        scope_label=parsed["scope_label"],
        difficulty=data.get("difficulty") or "medium",
        questions=parsed["questions"],
        marks=parsed["marks"],
        minutes=parsed["minutes"],
        sort_order=100,
    )
    session.add(exam)
    await session.flush()
    await log_admin_action(
        session, message.from_user.id, "exam_add", target_id=exam.id,
        details={"subject": subject, "title": parsed["title"]},
    )
    await state.clear()
    facts = [f"{exam.questions} سؤال"] if exam.questions else []
    if exam.marks:
        facts.append(f"{exam.marks} درجة")
    if exam.minutes:
        facts.append(f"{exam.minutes} دقيقة")
    await message.answer(
        "✅ اتضاف الامتحان للمكتبة:\n\n"
        f"<b>{html.escape(exam.title)}</b>\n"
        f"{subject_name(subject)} · {SCOPE_NAMES.get(exam.scope, '')} · {difficulty_name(exam.difficulty)}\n"
        + (" · ".join(facts) + "\n" if facts else "")
        + f"{html.escape(exam.url)}",
        reply_markup=_back("adm:exams"),
    )


# ─────────────────────────────── حذف ───────────────────────────────


@router.callback_query(F.data == "adm:exa:del")
async def delete_list(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    await callback.answer()
    rows = (
        await session.execute(
            select(Exam).where(Exam.is_active.is_(True)).order_by(Exam.subject, Exam.sort_order).limit(30)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    for exam in rows:
        label = f"{subject_name(exam.subject)} — {exam.title}"[:60]
        kb.button(text=label, callback_data=f"adm:exad:{exam.id}")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:exams"))
    if not rows:
        await callback.message.edit_text("مفيش امتحانات مفعّلة.", reply_markup=_back())
        return
    await callback.message.edit_text("🗑️ اختر الامتحان اللي تمسحه:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:exad:"))
async def delete_confirm(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    await callback.answer()
    exam_id = int(callback.data.split(":")[2])
    exam = await session.get(Exam, exam_id)
    if exam is None:
        await callback.message.edit_text("الامتحان مش موجود.", reply_markup=_back())
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ أيوه امسحه", callback_data=f"adm:exadok:{exam_id}")
    kb.button(text="🔙 رجوع", callback_data="adm:exa:del")
    kb.adjust(1)
    await callback.message.edit_text(
        f"متأكد تمسح <b>{html.escape(exam.title)}</b> ({subject_name(exam.subject)})؟\n"
        "الطلبة اللي استلموه مش هيتأثروا، والامتحان مش هيتوزّع تاني.",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:exadok:"))
async def delete_do(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    exam_id = int(callback.data.split(":")[2])
    exam = await session.get(Exam, exam_id)
    if exam is None:
        await callback.answer("الامتحان مش موجود.", show_alert=True)
        return
    exam.is_active = False
    await log_admin_action(
        session, callback.from_user.id, "exam_delete", target_id=exam_id,
        details={"title": exam.title},
    )
    await callback.answer("اتمسح ✅")
    await callback.message.edit_text(
        f"🗑️ اتمسح: <b>{html.escape(exam.title)}</b>", reply_markup=_back()
    )


# ─────────────────────────── مين استلم إيه ───────────────────────────


@router.callback_query(F.data == "adm:exa:who")
async def who_received(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    await callback.answer()
    rows = (
        await session.execute(
            select(ExamClaim, Exam, User)
            .join(Exam, Exam.id == ExamClaim.exam_id, isouter=True)
            .join(User, User.id == ExamClaim.user_id, isouter=True)
            .order_by(ExamClaim.created_at.desc())
            .limit(20)
        )
    ).all()
    if not rows:
        await callback.message.edit_text("محدش استلم امتحانًا لسه.", reply_markup=_back())
        return
    lines = ["📥 <b>آخر من استلموا امتحانات</b>\n"]
    for claim, exam, user in rows:
        name = html.escape((user.first_name if user else "") or "طالب")
        when = claim.created_at.astimezone(timezone.utc).strftime("%m-%d %H:%M") if claim.created_at else ""
        title = html.escape(exam.title) if exam else "—"
        lines.append(
            f"• {name} · <code>{claim.user_id}</code> — {subject_name(claim.subject)} · {title} · {when}"
        )
    await callback.message.edit_text("\n".join(lines), reply_markup=_back())


# ─────────────────────── إعادة ضبط استحقاق طالب ───────────────────────


@router.callback_query(F.data == "adm:exa:reset")
async def reset_start(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    await callback.answer()
    await state.set_state(ExamAdminStates.reset)
    await callback.message.edit_text(
        "♻️ ابعت رقم تيليجرام (User ID) بتاع الطالب، وهو موجود في «مين استلم إيه».",
        reply_markup=_back("adm:exams"),
    )


@router.message(ExamAdminStates.reset, F.text)
async def reset_user(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if not await guard(message, session, PERMISSION):
        return
    digits = re.sub(r"[^\d]", "", (message.text or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
    if not digits:
        await message.answer("محتاج رقم تيليجرام صحيح (أرقام فقط).")
        return
    user_id = int(digits)
    claims = (
        await session.execute(select(ExamClaim).where(ExamClaim.user_id == user_id))
    ).scalars().all()
    await state.clear()
    if not claims:
        await message.answer(
            f"الطالب <code>{user_id}</code> مش مستلم أي امتحان أصلًا — مفيش حاجة تتشال.",
            reply_markup=_back(),
        )
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="♻️ إعادة ضبط كل المواد", callback_data=f"adm:exar:{user_id}:all")
    for claim in claims:
        kb.button(
            text=f"♻️ {subject_name(claim.subject)}",
            callback_data=f"adm:exar:{user_id}:{claim.subject}",
        )
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:exams"))
    received = " · ".join(subject_name(c.subject) for c in claims)
    await message.answer(
        f"الطالب <code>{user_id}</code> استلم: {received}\n\n"
        "اختر اللي يتشال عشان يقدر يطلب من تاني:",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:exar:"))
async def reset_do(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    _, _, user_raw, target = callback.data.split(":", 3)
    user_id = int(user_raw)
    query = select(ExamClaim).where(ExamClaim.user_id == user_id)
    if target != "all":
        query = query.where(ExamClaim.subject == target)
    claims = (await session.execute(query)).scalars().all()
    for claim in claims:
        await session.delete(claim)
    await log_admin_action(
        session, callback.from_user.id, "exam_reset", target_id=user_id,
        details={"scope": target, "count": len(claims)},
    )
    await callback.answer(f"اتشال {len(claims)} استحقاق ✅", show_alert=False)
    await callback.message.edit_text(
        f"♻️ اتشال {len(claims)} استحقاق للطالب <code>{user_id}</code>"
        + ("" if target == "all" else f" في {subject_name(target)}")
        + ".",
        reply_markup=_back(),
    )


# ───────────────────────── طلبات غير متوفرة ─────────────────────────


@router.callback_query(F.data == "adm:exa:req")
async def open_requests(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, PERMISSION):
        return
    await callback.answer()
    rows = (
        await session.execute(
            select(ExamRequest).where(ExamRequest.status == "open")
            .order_by(ExamRequest.created_at.desc()).limit(10)
        )
    ).scalars().all()
    total = (
        await session.execute(
            select(func.count(ExamRequest.id)).where(ExamRequest.status == "open")
        )
    ).scalar_one()
    if not rows:
        await callback.message.edit_text("مفيش طلبات غير متوفرة.", reply_markup=_back())
        return
    lines = [f"📝 <b>طلبات غير متوفرة</b> ({total})\n"]
    for req in rows:
        who = f"<code>{req.user_id}</code>"
        what = subject_name(req.subject) if req.subject else "مادة غير محددة"
        if req.scope_label:
            what += f" · {req.scope_label}"
        if req.difficulty:
            what += f" · {difficulty_name(req.difficulty)}"
        when = req.created_at.astimezone(timezone.utc).strftime("%m-%d %H:%M") if req.created_at else ""
        lines.append(f"• {what} — {who} · {when}")
    lines.append("\nأضف الامتحان من «➕ إضافة امتحان».")
    await callback.message.edit_text("\n".join(lines), reply_markup=_back())
