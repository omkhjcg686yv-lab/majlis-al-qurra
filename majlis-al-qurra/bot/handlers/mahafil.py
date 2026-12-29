"""محافل المالك: استيراد التسجيلات وإرسالها بالمرجع، بلا صوت محفوظ عندنا.

الاستيراد مصمّم للاستخدام بالجملة: كل تحديث يُعالج ويُحفظ فورًا، والردود
تُجمع في رسالة ملخّص واحدة بعد هدوء التوجيه، فلا يغرق البوت ولا المحادثة.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import math
from collections import Counter

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.seed_mahafil import (
    DEFAULT_RECITER,
    MAHAFIL_IMPORT_HINT,
    MAHAFIL_RECITERS,
    MAHAFIL_RIWAYA_NOTE,
    mahafil_for,
    reciter_slug,
    reciter_title,
)
from bot.security.permissions import is_owner
from bot.services import mahafil_service
from bot.services.stats_service import record_event

logger = logging.getLogger(__name__)
router = Router(name="mahafil")

# مهلة الهدوء قبل إرسال ملخّص الاستيراد
BATCH_DEBOUNCE_SECONDS = 6.0
_batches: dict[int, dict] = {}
_batch_tasks: dict[int, asyncio.Task] = {}

AUDIO_DOC_EXTENSIONS = (".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aac", ".flac", ".amr")
VIDEO_DOC_EXTENSIONS = (".mp4", ".mov", ".mkv", ".webm", ".m4v")


def _reciter_short(slug: str) -> str:
    """اسم مختصر للقارئ يظهر في سطر العنصر."""
    return "المنشاوي" if slug == "minshawi" else ("الحصري" if slug == "husary" else slug)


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
    await _skip(message, "صور (مش فيديو)")


@router.message(F.text, ~F.text.startswith("/"))
async def import_text_skip(message: Message, session: AsyncSession, db_user) -> None:
    """منشور نصي محوّل من المالك: يُحسب في الملخص كمتخطّى، ولا يبتلع أي رسالة أخرى."""
    if not is_owner(message.from_user.id):
        raise SkipHandler
    username, chat_title = _forwarded_chat(message)
    if not username and not chat_title:
        raise SkipHandler
    await _skip(message, "نصوص (مش فيديو)")


async def _skip(message: Message, reason: str) -> None:
    state = _batch_for(message)
    state["skipped"][reason] += 1
    _schedule_summary(message.from_user.id)


def _forwarded_chat(message: Message) -> tuple[str | None, str | None]:
    """(اسم المستخدم، العنوان) للقناة أو الجروب الذي جاء منه المنشور المحوّل."""
    chat = getattr(message, "forward_from_chat", None)
    if chat is not None:
        return getattr(chat, "username", None), getattr(chat, "title", None)
    origin = getattr(message, "forward_origin", None)
    chat = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)
    if chat is not None:
        return getattr(chat, "username", None), getattr(chat, "title", None)
    return None, None


def _collection_of(message: Message) -> tuple[str, str | None]:
    """يحدد المجموعة: قسم معاذ لتحويل قنواته أو لوسم #معاذ، وإلا قسم المحافل."""
    username, chat_title = _forwarded_chat(message)
    source = (username or chat_title or "").strip() or None
    detected = mahafil_service.collection_for_chat(username, chat_title)
    caption = message.caption or ""
    if detected is None and ("#معاذ" in caption or "معاذ عليان" in caption):
        detected = mahafil_service.MUADH
    return detected or mahafil_service.MAHAFIL, source


async def _handle_import(message: Message, session: AsyncSession) -> None:
    if not is_owner(message.from_user.id):
        await message.answer("إضافة المحافل إلى البوت متاحة للمالك فقط.")
        return
    media = _media_of(message)
    if media is None:
        await _skip(message, "بلا ملف صوتي")
        return
    file_id, file_unique_id, kind, duration, file_size, file_name = media
    reciter = await mahafil_service.get_default_reciter(session)
    index = await mahafil_service.count_recordings(session, reciter=reciter) + 1
    collection, source_channel = _collection_of(message)
    if collection == mahafil_service.MUADH:
        # قسم معاذ لا يمرّ على مسار المحافل إطلاقًا: لا قارئ ولا وصف تلاوة
        tags = mahafil_service.hashtags_in(message.caption)
        title = mahafil_service.muadh_title(message.caption, index=index)
        # السلسلة تُكوَّن من هاشتاق صريح فقط: لا تُستنتج من أول كلمات العنوان
        series = (
            mahafil_service.series_from_hashtags(tags)
            or mahafil_service.MUADH_DEFAULT_SERIES
        )
        parsed = {
            "title": title,
            "hashtags": tags,
            "section": "unsorted",
            "surah_number": None,
            "ayah_from": None,
            "ayah_to": None,
        }
    else:
        default_section = await mahafil_service.get_default_section(session)
        parsed = mahafil_service.parse_caption(
            message.caption,
            file_name=file_name,
            index=index,
            default_section=default_section,
        )
        title = parsed["title"]
        series = None
    outcome = await mahafil_service.import_recording(
        session,
        file_id=file_id,
        file_unique_id=file_unique_id,
        title=title,
        media_kind=kind,
        reciter=reciter,
        section=parsed["section"],
        collection=collection,
        series=series,
        source_channel=source_channel,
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
    lines = ["📥 <b>نتيجة الاستيراد</b>", " · ".join(parts)]
    if skipped:
        reasons = "، ".join(f"{name}: {count}" for name, count in skipped.items())
        lines.append(f"⏭ تُخطّي <b>{sum(skipped.values())}</b> — {html.escape(reasons)}")
    lines.append("لعرضها: القسم المناسب في القائمة الرئيسية.")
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

@router.message(Command("mahfil_reciter"))
async def set_default_reciter(message: Message, session: AsyncSession, db_user) -> None:
    if not is_owner(message.from_user.id):
        await message.answer("هذا الأمر للمالك فقط.")
        return
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip():
        current = await mahafil_service.get_default_reciter(session)
        options = "\n".join(
            f"• <code>{slug}</code> — {meta['title']}" for slug, meta in MAHAFIL_RECITERS.items()
        )
        await message.answer(
            f"القارئ الافتراضي للاستيراد الآن: <b>{reciter_title(current)}</b>\n\n"
            f"لتغييره: <code>/mahfil_reciter husary</code>\n\n{options}"
        )
        return
    slug = reciter_slug(args[1].strip())
    if slug is None:
        await message.answer("قارئ غير معروف. أرسل /mahfil_reciter لعرض القراء.")
        return
    await mahafil_service.set_default_reciter(session, slug)
    await message.answer(f"✅ الاستيراد القادم يُنسب إلى <b>{reciter_title(slug)}</b>.")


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
        await _ack(callback)
        return
    row = await mahafil_service.get_recording(session, recording_id)
    if row is None:
        await _ack(callback, "التسجيل غير موجود.", alert=True)
        return
    if not row.file_id:
        await _ack(callback, "هذا التسجيل يحتاج إعادة توجيه من المالك.", alert=True)
        return
    await _ack(callback)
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
        await _ack(callback, "هذا الإجراء للمالك فقط.", alert=True)
        return
    total = await mahafil_service.count_recordings(session)
    if total == 0:
        await _ack(callback, "لا توجد محافل لمسحها.", alert=True)
        return
    await _ack(callback)
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ نعم، امسح الكل", callback_data="q:mahfil:clear:yes")
    kb.button(text="❌ إلغاء", callback_data="q:mahafil:0")
    kb.adjust(1)
    await callback.message.answer(
        f"⚠️ سيُحذف كل المحافل المستوردة ({total}). "
        "لن تُحذف من تيليجرام، لكن ستحتاج إعادة توجيهها لإضافتها من جديد.\n\nهل تريد المتابعة؟",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "q:mahfil:clear:yes")
async def do_clear(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    if not is_owner(db_user.id):
        await _ack(callback, "هذا الإجراء للمالك فقط.", alert=True)
        return
    removed = await mahafil_service.clear_recordings(session)
    await _ack(callback)
    kb = InlineKeyboardBuilder()
    kb.button(text="🔙 رجوع", callback_data="q:mahafil:0")
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    kb.adjust(2)
    await callback.message.edit_text(
        f"🧹 مُسح {removed} تسجيلًا.\n\n{MAHAFIL_IMPORT_HINT}",
        reply_markup=kb.as_markup(),
    )


# ---------------------------------------------------------------------------
# التصفح: أقسام ← سور ← عناصر، وبحث بالسورة
# ---------------------------------------------------------------------------

PAGE_SIZE = 6
SURAH_PAGE_SIZE = 10


class MahafilStates(StatesGroup):
    search_surah = State()


def _section_title(section: str) -> str:
    return mahafil_service.SECTIONS.get(section, section)


def _item_label(row) -> str:
    label = row.title if len(row.title) <= 46 else row.title[:45] + "…"
    return f"{'▶️' if row.file_id else '⏳'} {label}"


def _back_row(back: str = "q:mahafil:0") -> list:
    return [
        InlineKeyboardButton(text="🔙 رجوع", callback_data=back),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    ]


def _page_row(prefix: str, page: int, pages: int) -> list:
    row = []
    if page > 0:
        row.append(InlineKeyboardButton(text="⬅️", callback_data=f"{prefix}:{page - 1}"))
    row.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        row.append(InlineKeyboardButton(text="➡️", callback_data=f"{prefix}:{page + 1}"))
    return row


async def _ack(callback: CallbackQuery, text: str | None = None, *, alert: bool = False) -> None:
    """يُجيب الزر دون أن يُسقط المعالج: زر قديم على رسالة عُدّلت قد يرفض الرد."""
    try:
        if text is None:
            await callback.answer()
        else:
            await callback.answer(text, show_alert=alert)
    except TelegramBadRequest:
        pass
    except Exception:  # noqa: BLE001
        logger.debug("callback ack failed", exc_info=True)


async def _safe_edit(callback: CallbackQuery, text: str, markup) -> None:
    try:
        await callback.message.edit_text(text, reply_markup=markup)
    except Exception:  # noqa: BLE001
        await callback.message.answer(text, reply_markup=markup)


def _with_data(callback: CallbackQuery, data: str):
    """يعيد استخدام نفس الـ callback ببيانات مختلفة لبناء شاشة أخرى."""
    return callback.model_copy(update={"data": data})


async def _reciters_view(session: AsyncSession, db_user):
    """(نص، لوحة) قائمة القراء في المحافل مع عدد كل قارئ."""
    owner = is_owner(db_user.id)
    counts = await mahafil_service.reciter_counts(session)
    kb = InlineKeyboardBuilder()
    for slug, count in counts:
        kb.button(
            text=f"{reciter_title(slug)} ({count})",
            callback_data=f"q:mahafil:{slug}:0",
        )
    kb.adjust(1)
    if counts:
        kb.row(
            InlineKeyboardButton(
                text="🔎 بحث بالسورة في كل القراء", callback_data="q:mahfil:find:all"
            )
        )
    if owner:
        current = await mahafil_service.get_default_reciter(session)
        kb.row(
            InlineKeyboardButton(
                text=f"🎙 القارئ الافتراضي: {reciter_title(current)}",
                callback_data="noop",
            )
        )
    kb.row(*_back_row())
    total = sum(count for _, count in counts)
    if not counts:
        text = "🕌 <b>محافل القراء</b>\nلا توجد محافل بعد."
        if owner:
            text += f"\n\n{MAHAFIL_IMPORT_HINT}"
    else:
        lines = [
            "🕌 <b>محافل القراء</b>",
            f"عدد المحافل: <b>{total}</b> — اختر القارئ:",
            "",
            f"• {MAHAFIL_RIWAYA_NOTE}",
        ]
        if owner:
            lines += ["", f"➕ {MAHAFIL_IMPORT_HINT}"]
        text = "\n".join(lines)
    return text, kb.as_markup()


async def _sections_view(session: AsyncSession, db_user, slug: str):
    """(نص، لوحة) شاشة أقسام قارئ واحد — يشترك فيها الزر والنص القصير."""
    section_meta = mahafil_for(slug)
    if section_meta is None:
        return None
    owner = is_owner(db_user.id)
    total = await mahafil_service.count_recordings(session, reciter=slug)
    counts = await mahafil_service.section_counts(session, reciter=slug) if total else []

    kb = InlineKeyboardBuilder()
    for key, count in counts:
        kb.button(
            text=f"{_section_title(key)} ({count})",
            callback_data=f"q:mahfil:sec:{slug}:{key}:0",
        )
    kb.adjust(1)
    if total:
        kb.row(
            InlineKeyboardButton(text="🔎 بحث بالسورة", callback_data=f"q:mahfil:find:{slug}")
        )
    if owner and total:
        kb.row(
            InlineKeyboardButton(text="🔄 إعادة تصنيف", callback_data="q:mahfil:rederive"),
            InlineKeyboardButton(text="🗑 مسح الكل", callback_data="q:mahfil:clear"),
        )
    kb.row(*_back_row(back="q:mahafil:0"))

    head = f"🕌 <b>{html.escape(section_meta['title'])}</b>"
    if not total:
        body = "لا توجد محافل بعد."
        if owner:
            body += f"\n\n{MAHAFIL_IMPORT_HINT}"
        text = f"{head}\n{body}"
    else:
        lines = [
            head,
            f"عدد المحافل: <b>{total}</b> — اختر قسمًا:",
            "",
            f"• {MAHAFIL_RIWAYA_NOTE}",
        ]
        if owner:
            lines += ["", f"➕ {MAHAFIL_IMPORT_HINT}"]
        text = "\n".join(lines)
    return text, kb.as_markup()


@router.callback_query(F.data.startswith("q:mahafil:"))
async def browse_sections(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    """قائمة أقسام المصدر مع عدد كل قسم، ثم السور داخل القسم."""
    parts = callback.data.split(":")
    if len(parts) == 3:
        await _ack(callback)
        await record_event(session, db_user.id, "section_open", "mahafil")
        text, markup = await _reciters_view(session, db_user)
        await _safe_edit(callback, text, markup)
        return
    if len(parts) != 4:
        await _ack(callback)
        return
    _, _, slug, _page = parts
    view = await _sections_view(session, db_user, slug)
    if view is None:
        await _ack(callback, "لا يوجد قسم محافل لهذا القارئ.", alert=True)
        return
    await _ack(callback)
    await record_event(session, db_user.id, "section_open", f"mahafil:{slug}")
    text, markup = view
    await _safe_edit(callback, text, markup)


# ---------------------------------------------------------------------------
# الدخول النصي: «محافل» و«محافل الشيخ» تفتح القسم بدل الذهاب إلى المساعد
# ---------------------------------------------------------------------------

MAHAFIL_LIST_WORDS = ("محافل", "محفل", "المحافل")
# كلمات تدل على سؤال: مثل هذه الرسائل تبقى للمساعد الذكي
MAHAFIL_QUESTION_WORDS = (
    "؟", "?", "هل", "ايه", "إيه", "كام", "كم", "كيف", "ازاي", "إزاي",
    "ليه", "لماذا", "متى", "امتى", "فين", "أين", "اين", "مين",
    "يعنى", "يعني", "معنى", "معناها", "بتاع", "دى", "دي",
)
MAHAFIL_TEXT_MAX = 40


def is_mahafil_list_request(text: str) -> bool:
    """طلب قائمة قصير لا سؤال: «محافل الشيخ» نعم، «كم محفلًا عنده؟» لا."""
    t = " ".join((text or "").split())
    if not t or len(t) > MAHAFIL_TEXT_MAX:
        return False
    if any(word in t for word in MAHAFIL_QUESTION_WORDS):
        return False
    return any(word in t for word in MAHAFIL_LIST_WORDS)


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def mahafil_from_text(message: Message, session: AsyncSession, db_user) -> None:
    text = (message.text or "").strip()
    if not is_mahafil_list_request(text):
        raise SkipHandler  # ليس طلب قائمة: تبقى الرسالة للمساعد الذكي
    await record_event(session, db_user.id, "section_open", "mahafil")
    body, markup = await _reciters_view(session, db_user)
    await message.answer(body, reply_markup=markup)


@router.callback_query(F.data.startswith("q:mahfil:sec:"))
async def browse_surahs(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    parts = callback.data.split(":")
    # بيانات قديمة بلا قارئ: نعرض شاشة القراء بدل نسبة التسجيلات إلى قارئ خاطئ
    if len(parts) == 5:
        await _ack(callback)
        text, markup = await _reciters_view(session, db_user)
        await _safe_edit(callback, text, markup)
        return
    if len(parts) == 6:
        _, _, _, reciter, section, page_s = parts
    else:
        await _ack(callback)
        return
    try:
        page = int(page_s)
    except ValueError:
        page = 0
    rows = await mahafil_service.surah_counts(session, section, reciter=reciter)
    if not rows:
        await _ack(callback, "هذا القسم فاضي.", alert=True)
        return
    await _ack(callback)
    pages = max(1, math.ceil(len(rows) / SURAH_PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    chunk = rows[page * SURAH_PAGE_SIZE:(page + 1) * SURAH_PAGE_SIZE]
    kb = InlineKeyboardBuilder()
    for surah, count in chunk:
        key = "0" if surah is None else str(surah)
        kb.button(
            text=f"{mahafil_service.surah_label(surah)} ({count})",
            callback_data=f"q:mahfil:surah:{reciter}:{section}:{key}:0",
        )
    kb.adjust(2)
    kb.row(*_page_row(f"q:mahfil:sec:{reciter}:{section}", page, pages))
    kb.row(*_back_row(back=f"q:mahafil:{reciter}:0"))
    total = sum(count for _, count in rows)
    await _safe_edit(
        callback,
        f"🗂 <b>{html.escape(_section_title(section))}</b> — "
        f"{html.escape(reciter_title(reciter))}\n"
        f"{total} تسجيلًا في {len(rows)} سورة — الصفحة {page + 1}/{pages}\n"
        "اختر سورة:",
        kb.as_markup(),
    )


@router.callback_query(F.data.startswith("q:mahfil:surah:"))
async def browse_items(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    parts = callback.data.split(":")
    # بيانات قديمة بلا قارئ: شاشة القراء بدل نسبة خاطئة
    if len(parts) == 6:
        await _ack(callback)
        text, markup = await _reciters_view(session, db_user)
        await _safe_edit(callback, text, markup)
        return
    if len(parts) == 7:
        _, _, _, reciter, section, surah_s, page_s = parts
    else:
        await _ack(callback)
        return
    surah = int(surah_s) or None
    try:
        page = int(page_s)
    except ValueError:
        page = 0
    total = await mahafil_service.count_in(
        session, reciter=reciter, section=section, surah=surah
    )
    if not total:
        await _ack(callback, "لا توجد تسجيلات هنا.", alert=True)
        return
    await _ack(callback)
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    rows = await mahafil_service.list_in(
        session,
        reciter=reciter,
        section=section,
        surah=surah,
        offset=page * PAGE_SIZE,
        limit=PAGE_SIZE,
    )
    kb = InlineKeyboardBuilder()
    for row in rows:
        kb.button(text=_item_label(row), callback_data=f"q:mahfil:play:{row.id}")
    kb.adjust(1)
    kb.row(*_page_row(f"q:mahfil:surah:{reciter}:{section}:{surah_s}", page, pages))
    if is_owner(db_user.id):
        kb.row(
            InlineKeyboardButton(
                text="✏️ نقل هذه السورة",
                callback_data=f"q:mahfil:mv:s:{reciter}:{section}:{surah_s}",
            ),
            InlineKeyboardButton(
                text="✏️ نقل عنصر",
                callback_data=f"q:mahfil:mvi:{reciter}:{section}:{surah_s}:{page}",
            ),
        )
    kb.row(*_back_row(back=f"q:mahfil:sec:{reciter}:{section}:0"))
    await _safe_edit(
        callback,
        f"🗂 <b>{html.escape(_section_title(section))}</b> ← "
        f"<b>{html.escape(mahafil_service.surah_label(surah))}</b> — "
        f"{html.escape(reciter_title(reciter))}\n"
        f"{total} تسجيلًا — الصفحة {page + 1}/{pages}",
        kb.as_markup(),
    )


# ---------------------------------------------------------------------------
# البحث بالسورة
# ---------------------------------------------------------------------------

@router.callback_query(F.data.startswith("q:mahfil:find"))
async def ask_surah(callback: CallbackQuery, state: FSMContext) -> None:
    parts = callback.data.split(":")
    scope = parts[3] if len(parts) > 3 else "all"
    if scope != "all" and mahafil_for(scope) is None:
        scope = "all"
    await _ack(callback)
    await state.set_state(MahafilStates.search_surah)
    await state.update_data(scope=scope)
    kb = InlineKeyboardBuilder()
    kb.row(*_back_row())
    where = "في كل القراء" if scope == "all" else f"عند {reciter_title(scope)}"
    await callback.message.answer(
        f"🔎 اكتب اسم السورة {where}، مثل «يوسف» أو «البقرة» — بدون تشكيل أيضًا.",
        reply_markup=kb.as_markup(),
    )


@router.message(MahafilStates.search_surah, F.text)
async def do_search(message: Message, session: AsyncSession, state: FSMContext) -> None:
    data = await state.get_data()
    scope = data.get("scope") or "all"
    await state.clear()
    number = mahafil_service.surah_number_from_text(message.text or "")
    if number is None:
        await message.answer(
            "لم أتعرّف على اسم سورة في هذا النص. جرّب اسمًا مثل «يوسف» أو «البقرة»."
        )
        return
    reciter = None if scope == "all" else scope
    total = await mahafil_service.count_for_surah(session, number, reciter=reciter)
    if not total:
        await message.answer(f"لا توجد تسجيلات لـ{mahafil_service.surah_label(number)} بعد.")
        return
    await _show_surah_results(
        message, session, number, 0, from_callback=False, scope=scope
    )


async def _show_surah_results(
    target,
    session: AsyncSession,
    surah: int,
    page: int,
    *,
    from_callback: bool,
    scope: str = "all",
) -> None:
    reciter = None if scope == "all" else scope
    total = await mahafil_service.count_for_surah(session, surah, reciter=reciter)
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    rows = await mahafil_service.recordings_for_surah(
        session, surah, page * PAGE_SIZE, PAGE_SIZE, reciter=reciter
    )
    kb = InlineKeyboardBuilder()
    for row in rows:
        kb.button(
            text=(
                f"{_item_label(row)} · {_section_title(row.section)} · "
                f"{_reciter_short(row.reciter)}"
            ),
            callback_data=f"q:mahfil:play:{row.id}",
        )
    kb.adjust(1)
    kb.row(*_page_row(f"q:mahfil:found:{scope}:{surah}", page, pages))
    kb.row(*_back_row())
    where = "في كل القراء" if scope == "all" else f"عند {reciter_title(scope)}"
    text = (
        f"🔎 <b>{html.escape(mahafil_service.surah_label(surah))}</b> — "
        f"{total} تسجيلًا {where} (الصفحة {page + 1}/{pages})"
    )
    if from_callback:
        await _safe_edit(target, text, kb.as_markup())
    else:
        await target.answer(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("q:mahfil:found:"))
async def surah_results_page(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    parts = callback.data.split(":")
    # توافق خلفي: q:mahfil:found:<surah>:<page>
    if len(parts) == 5:
        _, _, _, surah_s, page_s = parts
        scope = "all"
    elif len(parts) == 6:
        _, _, _, scope, surah_s, page_s = parts
    else:
        await _ack(callback)
        return
    if scope != "all" and mahafil_for(scope) is None:
        scope = "all"
    await _ack(callback)
    await _show_surah_results(
        callback, session, int(surah_s), int(page_s), from_callback=True, scope=scope
    )


# ---------------------------------------------------------------------------
# تصحيح القسم (للمالك)
# ---------------------------------------------------------------------------

def _section_picker(prefix: str) -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    for key, title in mahafil_service.SECTIONS.items():
        kb.button(text=title, callback_data=f"{prefix}:{key}")
    kb.adjust(2)
    kb.row(*_back_row())
    return kb


@router.callback_query(F.data.startswith("q:mahfil:mv:s:"))
async def move_surah_pick(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    if not is_owner(db_user.id):
        await _ack(callback, "هذا الإجراء للمالك فقط.", alert=True)
        return
    parts = callback.data.split(":")
    if len(parts) == 6:
        # بيانات قديمة بلا قارئ: شاشة القراء بدل نقل يخص قارئًا خاطئًا
        await _ack(callback)
        text, markup = await _reciters_view(session, db_user)
        await _safe_edit(callback, text, markup)
        return
    else:
        _, _, _, _, reciter, section, surah_s = parts
    await _ack(callback)
    await _safe_edit(
        callback,
        f"انقل <b>{html.escape(mahafil_service.surah_label(int(surah_s) or None))}</b> "
        f"عند {html.escape(reciter_title(reciter))} "
        f"من «{html.escape(_section_title(section))}» إلى:",
        _section_picker(f"q:mahfil:set:s:{reciter}:{section}:{surah_s}").as_markup(),
    )


@router.callback_query(F.data.startswith("q:mahfil:set:s:"))
async def move_surah_apply(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    if not is_owner(db_user.id):
        await _ack(callback, "هذا الإجراء للمالك فقط.", alert=True)
        return
    parts = callback.data.split(":")
    if len(parts) == 7:
        # بيانات قديمة بلا قارئ: لا نقل بلا قارئ محدد
        await _ack(callback)
        text, markup = await _reciters_view(session, db_user)
        await _safe_edit(callback, text, markup)
        return
    else:
        _, _, _, _, reciter, old_section, surah_s, new_section = parts
    if new_section not in mahafil_service.SECTIONS:
        await _ack(callback, "قسم غير معروف.", alert=True)
        return
    moved = await mahafil_service.set_section_for_surah(
        session,
        reciter=reciter,
        section=old_section,
        surah=int(surah_s) or None,
        new_section=new_section,
    )
    await _ack(callback, f"نُقل {moved} تسجيلًا.")
    await browse_surahs(
        _with_data(callback, f"q:mahfil:sec:{reciter}:{old_section}:0"), session, db_user
    )


@router.callback_query(F.data.startswith("q:mahfil:mvi:"))
async def move_item_pick(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    if not is_owner(db_user.id):
        await _ack(callback, "هذا الإجراء للمالك فقط.", alert=True)
        return
    parts = callback.data.split(":")
    if len(parts) == 6:
        # بيانات قديمة بلا قارئ: شاشة القراء بدل قائمة عناصر من قارئ خاطئ
        await _ack(callback)
        text, markup = await _reciters_view(session, db_user)
        await _safe_edit(callback, text, markup)
        return
    _, _, _, reciter, section, surah_s, page_s = parts
    surah = int(surah_s) or None
    rows = await mahafil_service.list_in(
        session,
        reciter=reciter,
        section=section,
        surah=surah,
        offset=int(page_s) * PAGE_SIZE,
        limit=PAGE_SIZE,
    )
    if not rows:
        await _ack(callback, "لا توجد عناصر في هذه الصفحة.", alert=True)
        return
    await _ack(callback)
    kb = InlineKeyboardBuilder()
    for index, row in enumerate(rows, 1):
        label = row.title if len(row.title) <= 40 else row.title[:39] + "…"
        kb.button(text=f"{index}. {label}", callback_data=f"q:mahfil:mv:i:{row.id}")
    kb.adjust(1)
    kb.row(*_back_row(back=f"q:mahfil:surah:{reciter}:{section}:{surah_s}:{page_s}"))
    await _safe_edit(callback, "اختر العنصر الذي تريد نقل قسمه:", kb.as_markup())


@router.callback_query(F.data.startswith("q:mahfil:mv:i:"))
async def move_item_section(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    if not is_owner(db_user.id):
        await _ack(callback, "هذا الإجراء للمالك فقط.", alert=True)
        return
    recording_id = int(callback.data.rsplit(":", 1)[-1])
    row = await mahafil_service.get_recording(session, recording_id)
    if row is None:
        await _ack(callback, "العنصر غير موجود.", alert=True)
        return
    await _ack(callback)
    await _safe_edit(
        callback,
        f"انقل «{html.escape(row.title)}» إلى:",
        _section_picker(f"q:mahfil:set:i:{recording_id}").as_markup(),
    )


@router.callback_query(F.data.startswith("q:mahfil:set:i:"))
async def move_item_apply(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    if not is_owner(db_user.id):
        await _ack(callback, "هذا الإجراء للمالك فقط.", alert=True)
        return
    _, _, _, _, recording_id, new_section = callback.data.split(":")
    if new_section not in mahafil_service.SECTIONS:
        await _ack(callback, "قسم غير معروف.", alert=True)
        return
    ok = await mahafil_service.set_section_for_item(session, int(recording_id), new_section)
    await _ack(callback, "تم النقل." if ok else "العنصر غير موجود.")
    await browse_sections(_with_data(callback, "q:mahafil:0"), session, db_user)


@router.callback_query(F.data == "q:mahfil:rederive")
async def rederive(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    if not is_owner(db_user.id):
        await _ack(callback, "هذا الإجراء للمالك فقط.", alert=True)
        return
    fixed = await mahafil_service.rederive_sections(session)
    stats = await mahafil_service.reindex_surahs(session)
    await _ack(callback, 
        f"أُعيد تصنيف {fixed} تسجيلًا، وفُهرس {stats['indexed']} ذكرًا لسورة."
    )
    await browse_sections(_with_data(callback, "q:mahafil:0"), session, db_user)
