"""طلبات الامتحانات من الطلبة: في الجروب أو في الخاص.

البوت هنا يقرأ رسالة الطالب، يفهم المادة والنطاق والمستوى، ويبعت امتحانًا
واحدًا مناسبًا — ويرد في نفس المكان بردّ مرتبط برسالة الطالب (reply) حتى يبان
لمين الرد. لا يردّ على كلام ليس طلب امتحان، ولا على رسائل البوتات أو نفسه.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.services import exam_library
from bot.services.exam_library import SUBJECTS, SUBJECT_ORDER, subject_name
from bot.services.stats_service import record_event

logger = logging.getLogger(__name__)

router = Router(name="exams")

GROUP_TYPES = {"group", "supergroup"}


def _reply(message: Message, text: str) -> None:
    """رد مرتبط برسالة الطالب نفسها (يشتغل في الجروب والخاص)."""
    return message.reply(text, allow_sending_without_reply=True)


def _subject_keyboard(asker_id: int, intent) -> object:
    kb = InlineKeyboardBuilder()
    diff = intent.difficulty or "-"
    scope = intent.scope or "-"
    ordinal = str(intent.ordinal) if intent.ordinal else "-"
    for key in SUBJECT_ORDER:
        kb.button(
            text=SUBJECTS[key]["name"],
            callback_data=f"exs:{asker_id}:{key}:{diff}:{scope}:{ordinal}",
        )
    kb.adjust(2)
    return kb.as_markup()


async def _deliver(
    message: Message,
    session: AsyncSession,
    user_id: int,
    first_name: str,
    result: dict,
    raw_text: str,
) -> None:
    action = result.get("action")
    intent = result.get("intent")
    if action == "sent":
        exam = result["exam"]
        await _reply(message, exam_library.format_exam(exam))
        await record_event(session, user_id, "exam_sent", exam.subject)
        return
    if action == "already":
        await _reply(message, exam_library.already_message(intent.subject, first_name))
        return
    if action == "unavailable":
        await _reply(message, exam_library.unavailable_message(intent, first_name))
        await record_event(session, user_id, "exam_unavailable", intent.subject or "")
        return
    if action == "ask_subject":
        await message.reply(
            exam_library.ask_subject_message(),
            reply_markup=_subject_keyboard(user_id, intent),
            allow_sending_without_reply=True,
        )
        return
    logger.info("exam request unhandled (%s) for %s: %s", action, user_id, raw_text[:80])


@router.message(F.text & ~F.text.startswith("/"))
async def exam_request(message: Message, session: AsyncSession, state: FSMContext) -> None:
    user = message.from_user
    if user is None or user.is_bot:
        raise SkipHandler
    if await state.get_state():
        # المستخدم داخل خطوة أخرى (مثل لوحة المالك): لا نخطف رسالته
        raise SkipHandler
    text = (message.text or "").strip()
    if not text:
        raise SkipHandler
    result = await exam_library.handle_request(session, user.id, text)
    if result is None:
        raise SkipHandler
    await _deliver(message, session, user.id, user.first_name or "", result, text)


@router.callback_query(F.data.startswith("exs:"))
async def exam_subject_choice(callback: CallbackQuery, session: AsyncSession) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) < 4:
        await callback.answer()
        return
    asker_id = int(parts[1]) if parts[1].isdigit() else 0
    subject = parts[2]
    difficulty = None if parts[3] == "-" else parts[3]
    scope = None if len(parts) < 5 or parts[4] == "-" else parts[4]
    ordinal = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else None
    if callback.from_user.id != asker_id:
        await callback.answer("الأزرار دي لصاحب الطلب.", show_alert=True)
        return
    await callback.answer()
    result = await exam_library.handle_request(
        session, asker_id, f"امتحان {subject_name(subject)}", subject=subject,
        difficulty=difficulty, scope=scope, ordinal=ordinal,
    )
    if result is None:
        return
    action = result.get("action")
    intent = result.get("intent")
    if action == "sent":
        exam = result["exam"]
        await callback.message.edit_text(exam_library.format_exam(exam))
        await record_event(session, asker_id, "exam_sent", exam.subject)
    elif action == "already":
        await callback.message.edit_text(
            exam_library.already_message(intent.subject, callback.from_user.first_name or "")
        )
    elif action == "unavailable":
        await callback.message.edit_text(
            exam_library.unavailable_message(intent, callback.from_user.first_name or "")
        )
        await record_event(session, asker_id, "exam_unavailable", intent.subject or "")
