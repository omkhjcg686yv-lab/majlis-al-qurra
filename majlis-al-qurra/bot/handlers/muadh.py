"""قسم «معاذ عليان»: محاضرات ومقاطع بمراجع تيليجرام، بلا تخزين صوت.

نفس نموذج قسم المحافل: لا نحفظ بايتات، بل ``file_id`` يعيد تيليجرام إرساله
عند الطلب. الفرق أن التصفح هنا بالنوع والسلسلة والأحدث، لا بالسورة.
"""
from __future__ import annotations

import html
import json
import os
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.mahafil import _send_recording
from bot.keyboards.common import nav_kb
from bot.security.permissions import is_owner
from bot.services import mahafil_service
from bot.services.stats_service import record_event

router = Router(name="muadh")

PAGE_SIZE = 6
SEARCH_LIMIT = 10


class MuadhStates(StatesGroup):
    search = State()


def _esc(value: str | None) -> str:
    return html.escape(value or "")


def _short(title: str, limit: int = 46) -> str:
    text = " ".join((title or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _duration(seconds: int | None) -> str:
    if not seconds:
        return ""
    minutes, sec = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{sec:02d}" if hours else f"{minutes}:{sec:02d}"


def _item_label(row) -> str:
    kind = mahafil_service.MUADH_KIND_LABELS.get(row.media_kind, "ملف")
    took = _duration(row.duration)
    tail = f" · {took}" if took else ""
    return f"▶️ {_short(row.title)} ({kind}{tail})"


def _pager(kb: InlineKeyboardBuilder, base: str, page: int, total: int) -> None:
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    row: list[InlineKeyboardButton] = []
    if page > 0:
        row.append(InlineKeyboardButton(text="⬅️", callback_data=f"{base}:{page - 1}"))
    row.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        row.append(InlineKeyboardButton(text="➡️", callback_data=f"{base}:{page + 1}"))
    kb.row(*row)


async def _render_hub(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    total = await mahafil_service.muadh_total(session)
    kinds = await mahafil_service.muadh_kind_counts(session)
    kb = InlineKeyboardBuilder()
    kb.button(text="🆕 آخر الإضافات", callback_data="md:new:0")
    kb.button(text="🎧 حسب النوع", callback_data="md:kinds")
    kb.button(text="📚 السلاسل", callback_data="md:series")
    kb.button(text="🔎 بحث بكلمة", callback_data="md:search")
    last = (db_user.settings_json or {}).get("muadh_last")
    if isinstance(last, dict) and last.get("id"):
        kb.button(text="⏭️ آخر ما سمعت", callback_data="md:resume")
    kb.adjust(2)
    kb.row(*nav_kb("menu:main"))
    text = (
        f"🎙️ <b>{mahafil_service.MUADH_TITLE}</b>\n\n"
        "محاضرات ومقاطع تُشغَّل مباشرة من تيليجرام، بلا تحميل على البوت.\n"
        f"📚 عدد العناصر: <b>{total}</b>"
    )
    if kinds:
        parts = [
            f"{mahafil_service.MUADH_KIND_LABELS.get(kind, kind)}: {count}"
            for kind, count in kinds
        ]
        text += "\n" + " · ".join(parts)
    if not total:
        text += "\n\nلم يُضف شيء بعد. حين يحوّل المالك منشورات القناة إلى البوت تظهر هنا."
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


async def _render_list(
    callback: CallbackQuery,
    session: AsyncSession,
    *,
    base: str,
    page: int = 0,
    kind: str | None = None,
    series: str | None = None,
    heading: str = "",
) -> None:
    total = await mahafil_service.muadh_count(session, kind=kind, series=series)
    page = max(0, page)
    rows = await mahafil_service.muadh_list(
        session, kind=kind, series=series, offset=page * PAGE_SIZE, limit=PAGE_SIZE
    )
    kb = InlineKeyboardBuilder()
    for row in rows:
        kb.button(text=_item_label(row), callback_data=f"md:play:{row.id}")
    kb.adjust(1)
    if total > PAGE_SIZE:
        _pager(kb, base, page, total)
    kb.row(
        InlineKeyboardButton(text="🔙 رجوع", callback_data="m:muadh"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    text = f"🎙️ <b>{mahafil_service.MUADH_TITLE}</b> — {heading or 'آخر الإضافات'}\n"
    text += f"عدد العناصر: <b>{total}</b>"
    if not rows:
        text += "\n\nلا يوجد شيء هنا بعد."
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "m:muadh")
async def muadh_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "muadh")
    await _render_hub(callback, session, db_user)


@router.callback_query(F.data.startswith("md:new:"))
async def muadh_latest(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    try:
        page = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        page = 0
    await _render_list(callback, session, base="md:new", page=page, heading="آخر الإضافات")


@router.callback_query(F.data == "md:kinds")
async def muadh_kinds(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    kinds = await mahafil_service.muadh_kind_counts(session)
    kb = InlineKeyboardBuilder()
    for kind, count in kinds:
        kb.button(
            text=f"{mahafil_service.MUADH_KIND_LABELS.get(kind, kind)} ({count})",
            callback_data=f"md:kind:{kind}:0",
        )
    kb.adjust(2)
    kb.row(
        InlineKeyboardButton(text="🔙 رجوع", callback_data="m:muadh"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    text = "🎧 <b>حسب النوع</b>\n\nاختر نوع المحتوى:"
    if not kinds:
        text = "🎧 <b>حسب النوع</b>\n\nلا يوجد محتوى بعد."
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("md:kind:"))
async def muadh_by_kind(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    parts = callback.data.split(":")
    kind = parts[2] if len(parts) > 2 else ""
    try:
        page = int(parts[3]) if len(parts) > 3 else 0
    except ValueError:
        page = 0
    await _render_list(
        callback,
        session,
        base=f"md:kind:{kind}",
        page=page,
        kind=kind,
        heading=mahafil_service.MUADH_KIND_LABELS.get(kind, kind),
    )


@router.callback_query(F.data == "md:series")
async def muadh_series(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    series = await mahafil_service.muadh_series_counts(session, limit=10)
    kb = InlineKeyboardBuilder()
    for index, (name, count) in enumerate(series):
        kb.button(text=f"📚 {_short(name, 34)} ({count})", callback_data=f"md:ser:{index}:0")
    kb.adjust(1)
    kb.row(
        InlineKeyboardButton(text="🔙 رجوع", callback_data="m:muadh"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    text = "📚 <b>السلاسل</b>\n\nاختر سلسلة:"
    if not series:
        text = "📚 <b>السلاسل</b>\n\nلا توجد سلاسل بعد."
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("md:ser:"))
async def muadh_by_series(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    parts = callback.data.split(":")
    try:
        index = int(parts[2])
        page = int(parts[3]) if len(parts) > 3 else 0
    except (IndexError, ValueError):
        await callback.answer("سلسلة غير معروفة.", show_alert=True)
        return
    series = await mahafil_service.muadh_series_counts(session, limit=10)
    if index < 0 or index >= len(series):
        await callback.answer("تغيّرت القائمة، افتح السلاسل من جديد.", show_alert=True)
        return
    name = series[index][0]
    await _render_list(
        callback,
        session,
        base=f"md:ser:{index}",
        page=page,
        series=name,
        heading=f"سلسلة {_esc(_short(name, 40))}",
    )


async def _play(callback: CallbackQuery, session: AsyncSession, db_user, recording_id: int) -> None:
    row = await mahafil_service.get_recording(session, recording_id)
    if row is None or row.collection != mahafil_service.MUADH:
        await callback.answer("العنصر غير موجود.", alert=True)
        return
    if not row.file_id:
        await callback.answer("هذا العنصر يحتاج إعادة تحويل من المالك.", alert=True)
        return
    await callback.answer()
    try:
        await _send_recording(callback.message, row)
    except TelegramBadRequest as exc:
        import logging

        logging.getLogger(__name__).warning("muadh file_id rejected id=%s: %s", row.id, exc)
        await mahafil_service.mark_needs_reimport(session, row)
        await callback.message.answer(
            "⚠️ تعذّر إرسال هذا العنصر لأن مرجعه في تيليجرام لم يعد صالحًا. "
            "أعد تحويله إلى البوت ليُحدَّث."
        )
        return
    except Exception:  # noqa: BLE001
        await callback.message.answer("تعذّر إرسال العنصر، حاول بعد قليل.")
        return
    settings = dict(db_user.settings_json or {})
    settings["muadh_last"] = {"id": row.id, "title": row.title}
    db_user.settings_json = settings
    await record_event(session, db_user.id, "muadh_play", str(row.id))


@router.callback_query(F.data.startswith("md:play:"))
async def muadh_play(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    try:
        recording_id = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer()
        return
    await _play(callback, session, db_user, recording_id)


@router.callback_query(F.data == "md:resume")
async def muadh_resume(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    last = (db_user.settings_json or {}).get("muadh_last")
    if not isinstance(last, dict) or not last.get("id"):
        await callback.answer("لم تسمع شيئًا بعد.", show_alert=True)
        return
    await _play(callback, session, db_user, int(last["id"]))


@router.callback_query(F.data == "md:search")
async def muadh_search_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(MuadhStates.search)
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="🔙 رجوع", callback_data="m:muadh"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    await callback.message.edit_text(
        "🔎 <b>بحث في قسم معاذ عليان</b>\n\nاكتب كلمة من العنوان أو اسم السلسلة:",
        reply_markup=kb.as_markup(),
    )


@router.message(MuadhStates.search, F.text)
async def muadh_search_do(message: Message, session: AsyncSession, db_user, state: FSMContext) -> None:
    query = (message.text or "").strip()
    await state.clear()
    hits = await mahafil_service.muadh_search(session, query, limit=SEARCH_LIMIT)
    kb = InlineKeyboardBuilder()
    for row in hits:
        kb.button(text=_item_label(row), callback_data=f"md:play:{row.id}")
    kb.adjust(1)
    kb.row(
        InlineKeyboardButton(text="🔎 بحث تاني", callback_data="md:search"),
        InlineKeyboardButton(text="🔙 رجوع", callback_data="m:muadh"),
    )
    text = f"🔎 <b>نتائج البحث</b> عن «{_esc(query)}»\n"
    text += f"وُجد: <b>{len(hits)}</b>"
    if not hits:
        text += "\n\nجرّب كلمة أقصر أو من عنوان المحاضرة."
    await message.answer(text, reply_markup=kb.as_markup())


@router.message(F.text == "معاذ عليان")
async def muadh_from_text(message: Message, session: AsyncSession, db_user) -> None:
    """دخول نصي مباشر: «معاذ عليان» يفتح القسم."""
    await record_event(session, db_user.id, "section_open", "muadh")
    total = await mahafil_service.muadh_total(session)
    kinds = await mahafil_service.muadh_kind_counts(session)
    kb = InlineKeyboardBuilder()
    kb.button(text="🆕 آخر الإضافات", callback_data="md:new:0")
    kb.button(text="🎧 حسب النوع", callback_data="md:kinds")
    kb.button(text="📚 السلاسل", callback_data="md:series")
    kb.button(text="🔎 بحث بكلمة", callback_data="md:search")
    kb.adjust(2)
    kb.row(*nav_kb("menu:main"))
    text = (
        f"🎙️ <b>{mahafil_service.MUADH_TITLE}</b>\n\n"
        f"📚 عدد العناصر: <b>{total}</b>"
    )
    if kinds:
        text += "\n" + " · ".join(
            f"{mahafil_service.MUADH_KIND_LABELS.get(kind, kind)}: {count}"
            for kind, count in kinds
        )
    await message.answer(text, reply_markup=kb.as_markup())


@router.message(F.text == "محاضرات معاذ")
async def muadh_from_text_alt(message: Message, session: AsyncSession, db_user) -> None:
    await muadh_from_text(message, session, db_user)


@router.message(F.text == "/muadh_export")
async def muadh_export_hint(message: Message, session: AsyncSession, db_user) -> None:
    await muadh_export(message, session, db_user)


@router.message(F.text.startswith("/muadh_export"))
async def muadh_export(message: Message, session: AsyncSession, db_user) -> None:
    """يصدّر مراجع قسم معاذ إلى ملف بذرة في المستودع، فلا تضيع مع أول deploy."""
    if not is_owner(db_user.id):
        await message.answer("هذا الأمر للمالك فقط.")
        return
    payload = await mahafil_service.muadh_payload(session)
    target = Path(os.environ.get("MUADH_SEED_PATH") or mahafil_service.MUADH_SEED_PATH)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        await message.answer("تعذّر كتابة ملف البذرة على القرص. أُرسل لك المحتوى فقط.")
        return
    await message.answer_document(
        FSInputFile(target),
        caption=(
            f"🗂️ بذرة قسم معاذ: <b>{len(payload['items'])}</b> عنصر.\n"
            "احفظ هذا الملف في المستودع باسم <code>bot/content/muadh_seed.json</code> "
            "ليزداد القسم تلقائيًا عند كل إقلاع، وإلا ضاع مع أول deploy."
        ),
    )
