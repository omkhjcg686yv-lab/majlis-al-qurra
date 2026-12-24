"""محافل المالك: استيراد التسجيلات وإرسالها بالمرجع، بلا صوت محفوظ عندنا.

الاستيراد مصمّم للاستخدام بالجملة: كل تحديث يُعالج ويُحفظ فورًا، والردود
تُجمع في رسالة ملخّص واحدة بعد هدوء التوجيه، فلا يغرق البوت ولا المحادثة.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
from collections import Counter

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.seed_mahafil import MAHAFIL_IMPORT_HINT
from bot.security.permissions import is_owner
from bot.services import mahafil_service

logger = logging.getLogger(__name__)
router = Router(name="mahafil")

# مهلة الهدوء قبل إرسال ملخّص الاستيراد
BATCH_DEBOUNCE_SECONDS = 6.0
_batches: dict[int, dict] = {}
_batch_tasks: dict[int, asyncio.Task] = {}

AUDIO_DOC_EXTENSIONS = (".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aac", ".flac", ".amr")
VIDEO_DOC_EXTENSIONS = (".mp4", ".mov", ".mkv", ".webm", ".m4v")


def _document_kind(document) -> str | None:
    mime = (document.mime_type or "").lower()
    name = (document.file_name or "").lower()
    if mime.startswith("audio/") or name.endswith(AUDIO_DOC_EXTENSIONS):
        return "document"
    if mime.startswith("video/") or name.endswith(VIDEO_DOC_EXTENSIONS):
        return "video"
    return None


def _media_of(message: Message):
    """(file_id, file_unique_id, kind, duration, size, file_name) أو None."""
    if message.audio is not None:
        a = message.audio
        return a.file_id, a.file_unique_id, "audio", a.duration, a.file_size, a.file_name
    if message.voice is not None:
        v = message.voice
        return v.file_id, v.file_unique_id, "voice", v.duration, v.file_size, None
    if message.video is not None:
        v = message.video
        return v.file_id, v.file_unique_id, "video", v.duration, v.file_size, v.file_name
    if message.video_note is not None:
        v = message.video_note
        return v.file_id, v.file_unique_id, "video", v.duration, v.file_size, None
    if message.document is not None:
        kind = _document_kind(message.document)
        if kind is None:
            return None
        d = message.document
        return d.file_id, d.file_unique_id, kind, None, d.file_size, d.file_name
    return None


# ---------------------------------------------------------------------------
# الاستيراد
# ---------------------------------------------------------------------------

@router.message(F.audio | F.voice | F.video | F.video_note)
async def import_media(message: Message, session: AsyncSession, db_user) -> None:
    await _handle_import(message, session)


@router.message(F.document)
async def import_document(message: Message, session: AsyncSession, db_user) -> None:
    if _document_kind(message.document) is None:
        if is_owner(message.from_user.id):
            await _skip(message, "ملف غير صوتي")
            return
        raise SkipHandler  # ملف غير صوتي من غير المالك: يبقى للمسار العام
    await _handle_import(message, session)


@router.message(F.photo)
async def import_photo(message: Message, session: AsyncSession, db_user) -> None:
    if not is_owner(message.from_user.id):
        raise SkipHandler
    await _skip(message, "صور (غير مدعومة بعد)")


async def _skip(message: Message, reason: str) -> None:
    state = _batch_for(message)
    state["skipped"][reason] += 1
    _schedule_summary(message.from_user.id)


async def _handle_import(message: Message, session: AsyncSession) -> None:
    if not is_owner(message.from_user.id):
        await message.answer("إضافة المحافل إلى البوت متاحة للمالك فقط.")
        return
    media = _media_of(message)
    if media is None:
        await _skip(message, "بلا ملف صوتي")
        return
    file_id, file_unique_id, kind, duration, file_size, file_name = media
    default_section = await mahafil_service.get_default_section(session)
    index = await mahafil_service.count_recordings(session) + 1
    parsed = mahafil_service.parse_caption(
        message.caption,
        file_name=file_name,
        index=index,
        default_section=default_section,
    )
    outcome = await mahafil_service.import_recording(
        session,
        file_id=file_id,
        file_unique_id=file_unique_id,
        title=parsed["title"],
        media_kind=kind,
        section=parsed["section"],
        surah_number=parsed["surah_number"],
        ayah_from=parsed["ayah_from"],
        ayah_to=parsed["ayah_to"],
        hashtags=parsed["hashtags"],
        duration=duration,
        file_size=file_size,
    )
    # نحفظ فورًا: قد يرفض تيليجرام أي ردّ لاحق، فلا نضيّع الاستيراد
    await session.commit()
    state = _batch_for(message)
    state[outcome] += 1
    _schedule_summary(message.from_user.id)


# ---------------------------------------------------------------------------
# ملخّص الاستيراد
# ---------------------------------------------------------------------------

def _batch_for(message: Message) -> dict:
    state = _batches.get(message.from_user.id)
    if state is None:
        state = {
            "added": 0,
            "known": 0,
            "restored": 0,
            "skipped": Counter(),
            "chat_id": message.chat.id,
            "bot": message.bot,
        }
        _batches[message.from_user.id] = state
    else:
        state["chat_id"] = message.chat.id
        state["bot"] = message.bot
    return state


def _schedule_summary(user_id: int) -> None:
    task = _batch_tasks.pop(user_id, None)
    if task is not None:
        task.cancel()
    _batch_tasks[user_id] = asyncio.create_task(_flush_after_pause(user_id))


async def _flush_after_pause(user_id: int) -> None:
    try:
        await asyncio.sleep(BATCH_DEBOUNCE_SECONDS)
    except asyncio.CancelledError:
        return
    await flush_batch(user_id)


async def flush_batch(user_id: int) -> None:
    """يرسل ملخّص ما استُورد في هذه الدفعة (يُستدعى تلقائيًا أو من الاختبارات)."""
    state = _batches.pop(user_id, None)
    task = _batch_tasks.pop(user_id, None)
    if task is not None and not task.done() and task is not asyncio.current_task():
        task.cancel()
    if not state:
        return
    text = _summary_text(state)
    if not text:
        return
    try:
        await state["bot"].send_message(state["chat_id"], text)
    except Exception:  # noqa: BLE001
        logger.warning("mahafil summary failed user=%s", user_id)


def _summary_text(state: dict) -> str:
    added = state["added"]
    known = state["known"]
    restored = state["restored"]
    skipped: Counter = state["skipped"]
    if not (added or known or restored or skipped):
        return ""
    parts = [f"✅ أُضيف: <b>{added}</b>"]
    if known:
        parts.append(f"ℹ️ موجود من قبل: <b>{known}</b>")
    if restored:
        parts.append(f"♻️ استُعيد: <b>{restored}</b>")
    lines = ["📥 <b>نتيجة استيراد المحافل</b>", " · ".join(parts)]
    if skipped:
        reasons = "، ".join(f"{name}: {count}" for name, count in skipped.items())
        lines.append(f"⏭ تُخطّي <b>{sum(skipped.values())}</b> — {html.escape(reasons)}")
    lines.append("لعرضها: القرآن الكريم ← محافل الشيخ.")
    return "\n".join(lines)


@router.message(Command("mahfil_export"))
async def export_mahafils(message: Message, session: AsyncSession, db_user) -> None:
    """تصدير كل ما استُورد كملف JSON ليُلتزم في المستودع كبذرة دائمة."""
    if not is_owner(message.from_user.id):
        await message.answer("هذا الأمر للمالك فقط.")
        return
    payload = await mahafil_service.export_payload(session)
    total = len(payload["items"])
    data = json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")
    await message.answer_document(
        BufferedInputFile(data, filename="mahafil_seed.json"),
        caption=(
            f"📦 تصدير المحافل: <b>{total}</b> تسجيلًا.\n"
            "هذا الملف هو النسخة الدائمة: يُلتزم في المستودع كبذرة، "
            "فيبقى القسم بعد كل إعادة نشر بلا وحدة تخزين.\n"
            "المراجع صالحة لهذا البوت وحده؛ لو تغيّر التوكن تُبنى البذرة من جديد."
        ),
    )


# ---------------------------------------------------------------------------
# القسم الافتراضي (للتوجيه بالجملة)
# ---------------------------------------------------------------------------

@router.message(Command("mahfil_section"))
async def set_default_section(message: Message, session: AsyncSession, db_user) -> None:
    if not is_owner(message.from_user.id):
        await message.answer("هذا الأمر للمالك فقط.")
        return
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip():
        current = await mahafil_service.get_default_section(session)
        options = "\n".join(
            f"• <code>{key}</code> — {title}" for key, title in mahafil_service.SECTIONS.items()
        )
        await message.answer(
            f"القسم الافتراضي الحالي: <b>{mahafil_service.SECTIONS.get(current, current)}</b>\n\n"
            f"لتغييره: <code>/mahfil_section hafalat</code>\n\n{options}\n\n"
            "يُستخدم فقط حين لا يوضّح هاشتاق التسمية القسم."
        )
        return
    section = args[1].strip().lower()
    if section not in mahafil_service.SECTIONS:
        await message.answer("قسم غير معروف. أرسل /mahfil_section لعرض الأقسام.")
        return
    await mahafil_service.set_default_section(session, section)
    await message.answer(
        f"✅ القسم الافتراضي صار: <b>{mahafil_service.SECTIONS[section]}</b>\n"
        "ما لا يوضّحه الهاشتاق سيُسجَّل هنا، وكل ما لا يُعرف يبقى «غير مصنّف»."
    )


# ---------------------------------------------------------------------------
# الإرسال
# ---------------------------------------------------------------------------

async def _send_recording(message: Message, row) -> None:
    caption = f"🕌 {html.escape(row.title)}"
    if row.media_kind == "voice":
        await message.answer_voice(row.file_id)
    elif row.media_kind == "video":
        await message.answer_video(row.file_id, caption=caption)
    elif row.media_kind == "document":
        await message.answer_document(row.file_id, caption=caption)
    else:
        await message.answer_audio(row.file_id, caption=caption, title=row.title)


@router.callback_query(F.data.startswith("q:mahfil:play:"))
async def send_mahfil(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    try:
        recording_id = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer()
        return
    row = await mahafil_service.get_recording(session, recording_id)
    if row is None:
        await callback.answer("التسجيل غير موجود.", show_alert=True)
        return
    if not row.file_id:
        await callback.answer("هذا التسجيل يحتاج إعادة توجيه من المالك.", show_alert=True)
        return
    await callback.answer()
    try:
        await _send_recording(callback.message, row)
    except TelegramBadRequest as exc:
        # المرجع لم يعد صالحًا: ننساه ونطلب إعادة توجيه بدل إظهار خطأ
        logger.warning("mahfil file_id rejected id=%s: %s", row.id, exc)
        await mahafil_service.mark_needs_reimport(session, row)
        await callback.message.answer(
            "⚠️ تعذّر إرسال هذا التسجيل لأن مرجعه في تيليجرام لم يعد صالحًا. "
            "أعد توجيه التسجيل إلى البوت ليُحدَّث."
        )
    except Exception:  # noqa: BLE001
        logger.exception("failed to send mahfil id=%s", row.id)
        await callback.message.answer("تعذّر إرسال التسجيل، حاول بعد قليل.")


# ---------------------------------------------------------------------------
# المسح (للمالك)
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "q:mahfil:clear")
async def ask_clear(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    if not is_owner(db_user.id):
        await callback.answer("هذا الإجراء للمالك فقط.", show_alert=True)
        return
    total = await mahafil_service.count_recordings(session)
    if total == 0:
        await callback.answer("لا توجد محافل لمسحها.", show_alert=True)
        return
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ نعم، امسح الكل", callback_data="q:mahfil:clear:yes")
    kb.button(text="❌ إلغاء", callback_data="q:mahafil:minshawi:0")
    kb.adjust(1)
    await callback.message.answer(
        f"⚠️ سيُحذف كل المحافل المستوردة ({total}). "
        "لن تُحذف من تيليجرام، لكن ستحتاج إعادة توجيهها لإضافتها من جديد.\n\nهل تريد المتابعة؟",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "q:mahfil:clear:yes")
async def do_clear(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    if not is_owner(db_user.id):
        await callback.answer("هذا الإجراء للمالك فقط.", show_alert=True)
        return
    removed = await mahafil_service.clear_recordings(session)
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text="🔙 رجوع", callback_data="q:mahafil:minshawi:0")
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    kb.adjust(2)
    await callback.message.edit_text(
        f"🧹 مُسح {removed} تسجيلًا.\n\n{MAHAFIL_IMPORT_HINT}",
        reply_markup=kb.as_markup(),
    )
