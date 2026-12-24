"""قسم القرآن الكريم — مكتبة صوتية للقراء والسور."""
from __future__ import annotations

import html
import logging
import math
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
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.reciter_availability import available_surahs, is_surah_available, surah_count
from bot.content.seed_mahafil import MAHAFIL_IMPORT_HINT, MAHAFIL_RIWAYA_NOTE, mahafil_for
from bot.content.seed_utmani import UTMANI_VIDEOS
from bot.content.surahs import SURAH_BY_NUMBER, SURAHS
from bot.database.models import Favorite, Reciter
from bot.keyboards.common import back_home, main_menu, nav_kb, paginate_kb
from bot.security.permissions import is_owner
from bot.services import (
    actions_service,
    audio_cache,
    haram_thumb_service,
    mahafil_service,
    quran_service,
)
from bot.services.http import HttpError
from bot.services.stats_service import record_event

logger = logging.getLogger(__name__)
router = Router(name="quran")

PAGE_SIZE = 8
SURAH_PAGE_SIZE = 12
UTMANI_PAGE_SIZE = 6
MAHAFIL_PAGE_SIZE = 6


async def _safe_edit_text(message: Message, text: str, reply_markup=None) -> None:
    """يعدّل رسالة نصية، أو يستبدل رسالة صورة برسالة نصية جديدة."""
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except Exception:  # noqa: BLE001
        try:
            await message.delete()
        except Exception:  # noqa: BLE001
            pass
        await message.answer(text, reply_markup=reply_markup)


async def _show_photo(
    callback: CallbackQuery,
    photo_path: str,
    caption: str,
    reply_markup,
) -> None:
    """يعرض صورة جديدة أو يستبدل الصورة الحالية، بدل رسالة نصية سابقة."""
    if getattr(callback.message, "photo", None):
        try:
            await callback.message.edit_media(
                InputMediaPhoto(media=FSInputFile(photo_path)),
                reply_markup=reply_markup,
            )
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        await callback.message.delete()
    except Exception:  # noqa: BLE001
        pass
    try:
        await callback.message.answer_photo(
            FSInputFile(photo_path),
            caption=caption,
            reply_markup=reply_markup,
        )
    except Exception:  # noqa: BLE001
        await callback.message.answer(caption, reply_markup=reply_markup)


class QuranStates(StatesGroup):
    search_reciter = State()
    search_surah = State()


def _style_label(reciter: Reciter) -> str:
    if "المعلِّم" in reciter.name_ar or "المعلم" in reciter.name_ar:
        return "المصحف المعلِّم"
    if "1387" in reciter.name_ar:
        return "تسجيل عام 1387هـ"
    return "مجوَّد" if reciter.style == "mujawwad" else "مرتَّل"


async def _reciter_groups_page(session: AsyncSession, page: int):
    """قائمة القراء مجمّعة بالاسم: صف واحد لكل قارئ مع عدد نسخه.

    الفهرس الكامل يضم 300+ نسخة لأكثر من 280 قارئًا؛ عرض نسخة في كل زر يجعل
    القائمة عشرات الصفحات، فنعرض القارئ مرة ثم نعرض نسخه عند اختياره.
    """
    total = (
        await session.execute(
            select(func.count(func.distinct(Reciter.name_ar))).where(Reciter.is_active.is_(True))
        )
    ).scalar_one()
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    rows = (
        await session.execute(
            select(Reciter.name_ar, func.count(Reciter.id), func.min(Reciter.id))
            .where(Reciter.is_active.is_(True))
            .group_by(Reciter.name_ar)
            .order_by(func.min(Reciter.sort_order), func.min(Reciter.id))
            .offset(page * PAGE_SIZE)
            .limit(PAGE_SIZE)
        )
    ).all()
    return rows, pages


@router.callback_query(F.data == "m:quran")
async def quran_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "quran")
    kb = InlineKeyboardBuilder()
    kb.button(text="🎙️ المنشاوي", callback_data="q:minshawi")
    kb.button(text="🎙️ محمود خليل الحصري", callback_data="q:husary")
    kb.button(text="🎙️ محمود علي البنا", callback_data="q:banna")
    kb.button(text="🎙️ مصطفى إسماعيل", callback_data="q:ismail")
    kb.button(text="🎙️ أحمد نعينع", callback_data="q:naina")
    kb.button(text="🎙️ محمد أبو السعود العتموني", callback_data="q:utmani:0")
    kb.button(text="🕌 محافل المنشاوي", callback_data="q:mahafil:minshawi:0")
    kb.button(text="🎙️ قائمة القراء", callback_data="q:reciters:0")
    kb.button(text="🔎 البحث عن قارئ", callback_data="q:search_reciter")
    kb.button(text="🔎 البحث عن سورة", callback_data="q:search_surah")
    kb.button(text="⏯️ متابعة آخر استماع", callback_data="q:last")
    kb.adjust(2)
    kb.row(*nav_kb("menu:main"))
    text = (
        "📖 <b>القرآن الكريم</b>\n\n"
        "مكتبة صوتية منظمة لأشهر القراء. اختر قارئًا لتصفح سوره، "
        "أو ابحث عن قارئ أو سورة بالاسم.\n\n"
        "عدد القراء المتاحين حاليًا: <b>{count}</b>".format(
            count=(await session.execute(
                select(func.count(func.distinct(Reciter.name_ar))).where(Reciter.is_active.is_(True))
            )).scalar_one()
        )
    )
    await _safe_edit_text(callback.message, text, kb.as_markup())


@router.callback_query(F.data == "q:minshawi")
async def quran_minshawi(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    section = mahafil_for("minshawi")
    extra = []
    note = None
    if section is not None:
        total = await mahafil_service.count_recordings(session)
        label = f"🕌 محافل الشيخ ({total} تسجيلًا)" if total else "🕌 محافل الشيخ"
        extra = [(label, "q:mahafil:minshawi:0")]
        note = "🕌 وللشيخ محافل مسجّلة من المساجد والمناسبات، منفصلة عن نسخ المصحف الكاملة."
    await _reciter_family(
        callback,
        session,
        "minshawi%",
        "تلاوات الشيخ محمد صديق المنشاوي",
        "تلاوات الشيخ محمد صديق المنشاوي غير متاحة حاليًا.",
        extra_buttons=extra,
        note=note,
    )


@router.callback_query(F.data.startswith("q:mahafil:"))
async def quran_mahafil(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    """محافل الشيخ كما استوردها المالك: قائمة مرقّمة، والإرسال بالمرجع."""
    parts = callback.data.split(":")
    if len(parts) != 4:
        await callback.answer()
        return
    _, _, slug, page_s = parts
    section = mahafil_for(slug)
    if section is None:
        await callback.answer("لا يوجد قسم محافل لهذا القارئ.", show_alert=True)
        return
    try:
        page = int(page_s)
    except ValueError:
        page = 0
    total = await mahafil_service.count_recordings(session)
    pages = max(1, math.ceil(total / MAHAFIL_PAGE_SIZE)) if total else 1
    page = max(0, min(page, pages - 1))
    rows = (
        await mahafil_service.list_recordings(
            session, page * MAHAFIL_PAGE_SIZE, MAHAFIL_PAGE_SIZE
        )
        if total
        else []
    )
    await callback.answer()
    await record_event(session, db_user.id, "section_open", f"mahafil:{slug}")

    owner = is_owner(db_user.id)
    kb = InlineKeyboardBuilder()
    for row in rows:
        label = row.title if len(row.title) <= 48 else row.title[:47] + "…"
        prefix = "▶️" if row.file_id else "⏳"
        kb.button(text=f"{prefix} {label}", callback_data=f"q:mahfil:play:{row.id}")
    kb.adjust(1)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"q:mahafil:{slug}:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"q:mahafil:{slug}:{page + 1}"))
    kb.row(*nav)
    if owner:
        kb.row(InlineKeyboardButton(text="🗑 مسح كل المحافل", callback_data="q:mahfil:clear"))
    kb.row(
        InlineKeyboardButton(text="🔙 رجوع", callback_data=f"q:{slug}"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )

    head = f"🕌 <b>{html.escape(section['title'])}</b>"
    if not total:
        body = "لا توجد محافل بعد."
        if owner:
            body += f"\n\n{MAHAFIL_IMPORT_HINT}"
        text = f"{head}\n{body}"
    else:
        lines = [
            head,
            f"الصفحة {page + 1}/{pages} — عدد المحافل: <b>{total}</b>",
            "",
            f"• {MAHAFIL_RIWAYA_NOTE}",
            f"• {section['note']}",
        ]
        if owner:
            lines += ["", f"➕ {MAHAFIL_IMPORT_HINT}"]
        text = "\n".join(lines)
    await _safe_edit_text(callback.message, text, kb.as_markup())


async def _reciter_family(
    callback: CallbackQuery,
    session: AsyncSession,
    slug_prefix: str,
    title: str,
    empty_text: str,
    extra_buttons: list[tuple[str, str]] | None = None,
    note: str | None = None,
) -> None:
    rows = (
        await session.execute(
            select(Reciter)
            .where(Reciter.is_active.is_(True), Reciter.slug.like(slug_prefix))
            .order_by(Reciter.sort_order, Reciter.id)
        )
    ).scalars().all()
    if not rows:
        await _safe_edit_text(callback.message, empty_text, back_home("m:quran"))
        return
    kb = InlineKeyboardBuilder()
    for label, data in extra_buttons or []:
        kb.button(text=label, callback_data=data)
    for r in rows:
        kb.button(text=f"🎙️ {r.name_ar}", callback_data=f"q:reciter:{r.id}:0")
    kb.adjust(1)
    kb.row(*nav_kb("m:quran"))
    text = (
        f"🎙️ <b>{title}</b>\n\n"
        "اختر النسخة التي تريد الاستماع إليها — كل نسخة تضم 114 سورة كاملة:"
    )
    if note:
        text += f"\n\n{note}"
    await _safe_edit_text(callback.message, text, kb.as_markup())


@router.callback_query(F.data == "q:husary")
async def quran_husary(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    await _reciter_family(
        callback,
        session,
        "husary%",
        "تلاوات الشيخ محمود خليل الحصري",
        "تلاوات الشيخ محمود خليل الحصري غير متاحة حاليًا.",
    )


@router.callback_query(F.data == "q:banna")
async def quran_banna(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    await _reciter_family(
        callback,
        session,
        "banna%",
        "تلاوات الشيخ محمود علي البنا",
        "تلاوات الشيخ محمود علي البنا غير متاحة حاليًا.",
    )


@router.callback_query(F.data == "q:ismail")
async def quran_ismail(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    await _reciter_family(
        callback,
        session,
        "mustafa_ismail%",
        "تلاوات الشيخ مصطفى إسماعيل",
        "تلاوات الشيخ مصطفى إسماعيل غير متاحة حاليًا.",
    )


@router.callback_query(F.data == "q:naina")
async def quran_naina(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    await _reciter_family(
        callback,
        session,
        "ahmad_naina%",
        "تلاوات الشيخ أحمد نعينع",
        "تلاوات الشيخ أحمد نعينع غير متاحة حاليًا.",
    )


@router.callback_query(F.data.startswith("q:utmani:"))
async def quran_utmani(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    _, _, page_s = callback.data.split(":")
    page = int(page_s)
    total = len(UTMANI_VIDEOS)
    pages = max(1, math.ceil(total / UTMANI_PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    chunk = UTMANI_VIDEOS[page * UTMANI_PAGE_SIZE:(page + 1) * UTMANI_PAGE_SIZE]
    await record_event(session, db_user.id, "section_open", "utmani")
    kb = InlineKeyboardBuilder()
    for i, item in enumerate(chunk, 1):
        kb.button(text=f"▶️ {i}", url=item["url"])
    kb.adjust(3)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"q:utmani:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"q:utmani:{page + 1}"))
    kb.row(*nav)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="m:quran"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    caption = (
        f"🎙️ <b>تلاوات الشيخ محمد أبو السعود العتموني</b>\n"
        f"من قناته الرسمية على يوتيوب ({total} تلاوة) — الصفحة {page + 1}/{pages}\n"
        "اضغط على رقم التلاوة لمشاهدتها على يوتيوب:"
    )
    grid_items = [{"title": v["title"], "thumb": v["thumb"]} for v in chunk]
    grid_path = await haram_thumb_service.render_grid_async(
        grid_items,
        page,
        pages,
        header=f"تلاوات الشيخ محمد أبو السعود العتموني — صفحة {page + 1} من {pages}",
    )
    try:
        await _show_photo(callback, grid_path, caption, kb.as_markup())
    finally:
        try:
            os.remove(grid_path)
        except OSError:
            pass


@router.callback_query(F.data.startswith("q:reciters:"))
async def quran_reciters(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    groups, pages = await _reciter_groups_page(session, page)
    if not groups:
        await callback.message.edit_text("لا يوجد قراء مضافون بعد.", reply_markup=back_home("m:quran"))
        return
    kb = InlineKeyboardBuilder()
    for name_ar, copies, first_id in groups:
        label = f"🎙️ {name_ar}" + (f" ({copies})" if copies > 1 else "")
        kb.button(text=label, callback_data=f"q:rgrp:{first_id}")
    kb.adjust(1)
    kb.row(*nav_kb("m:quran"))
    # أزرار الصفحات
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"q:reciters:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"q:reciters:{page + 1}"))
    kb.row(*nav)
    await callback.message.edit_text(
        f"🎙️ <b>قائمة القراء</b> — صفحة {page + 1} من {pages}\nاختر قارئًا:",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("q:rgrp:"))
async def quran_reciter_group(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    """قارئ واحد بعدة نسخ: نعرض نسخه، وإن كانت نسخة واحدة نفتحها مباشرة."""
    anchor = await session.get(Reciter, int(callback.data.split(":")[2]))
    if anchor is None or not anchor.is_active:
        await callback.answer("القارئ غير متاح.", show_alert=True)
        return
    rows = (
        await session.execute(
            select(Reciter)
            .where(Reciter.is_active.is_(True), Reciter.name_ar == anchor.name_ar)
            .order_by(Reciter.sort_order, Reciter.id)
        )
    ).scalars().all()
    if not rows:
        await callback.answer("القارئ غير متاح.", show_alert=True)
        return
    await callback.answer()
    if len(rows) == 1:
        await _reciter_detail(callback, session, db_user, rows[0], 0)
        return
    kb = InlineKeyboardBuilder()
    for r in rows:
        kb.button(text=f"🎙️ {r.riwaya or _style_label(r)}", callback_data=f"q:reciter:{r.id}:0")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="🔙 قائمة القراء", callback_data="q:reciters:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await _safe_edit_text(
        callback.message,
        f"🎙️ <b>{html.escape(anchor.name_ar)}</b>\n\n"
        f"النسخ المتاحة ({len(rows)}): اختر النسخة التي تريد الاستماع إليها.",
        kb.as_markup(),
    )


async def _reciter_detail(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user,
    reciter: Reciter,
    list_page: str | int,
) -> None:
    fav = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id,
                Favorite.item_type == "reciter",
                Favorite.item_id == str(reciter.id),
            )
        )
    ).scalar_one_or_none()
    style = _style_label(reciter)
    count = surah_count(reciter.slug)
    lines = [f"🎙️ <b>{html.escape(reciter.name_ar)}</b>"]
    if reciter.name_en:
        lines.append(html.escape(reciter.name_en))
    lines += [
        "",
        f"• الرواية: {html.escape(reciter.riwaya)}",
        f"• الأداء: {style}",
        f"• عدد السور المتاحة: {count} سورة" + (" كاملة" if count == 114 else ""),
    ]
    if reciter.bio:
        lines += ["", html.escape(reciter.bio)]
    text = "\n".join(lines)
    kb = InlineKeyboardBuilder()
    kb.button(text="📜 سور القارئ", callback_data=f"q:surahs:{reciter.id}:0")
    kb.button(
        text="💔 إزالة من المفضلة" if fav else "❤️ إضافة للمفضلة",
        callback_data=f"q:favrec:{reciter.id}",
    )
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data=f"q:reciters:{list_page}"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("q:reciter:"))
async def quran_reciter_detail(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    _, _, rid, list_page = callback.data.split(":")
    reciter = await session.get(Reciter, int(rid))
    if reciter is None or not reciter.is_active:
        await callback.answer("القارئ غير متاح.", show_alert=True)
        return
    await _reciter_detail(callback, session, db_user, reciter, list_page)


@router.callback_query(F.data.startswith("q:favrec:"))
async def quran_fav_reciter(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    rid = int(callback.data.split(":")[2])
    reciter = await session.get(Reciter, rid)
    if reciter is None:
        await callback.answer("القارئ غير متاح.", show_alert=True)
        return
    fav = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id,
                Favorite.item_type == "reciter",
                Favorite.item_id == str(rid),
            )
        )
    ).scalar_one_or_none()
    if fav:
        await session.delete(fav)
        await callback.answer("أُزيل من المفضلة.")
    else:
        session.add(Favorite(user_id=db_user.id, item_type="reciter", item_id=str(rid), title=reciter.name_ar))
        await callback.answer("أُضيف إلى المفضلة ❤️")
    await quran_reciter_detail(callback, session, db_user)


@router.callback_query(F.data.startswith("q:surahs:"))
async def quran_surahs(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    _, _, rid, page_s = callback.data.split(":")
    rid, page = int(rid), int(page_s)
    reciter = await session.get(Reciter, rid)
    if reciter is None:
        await callback.answer("القارئ غير متاح.", show_alert=True)
        return
    numbers = available_surahs(reciter.slug)
    total_pages = max(1, math.ceil(len(numbers) / SURAH_PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    chunk_numbers = numbers[page * SURAH_PAGE_SIZE:(page + 1) * SURAH_PAGE_SIZE]
    kb = InlineKeyboardBuilder()
    for number in chunk_numbers:
        s = SURAH_BY_NUMBER.get(number)
        if s is None:
            continue
        kb.button(text=f"{s.number}. {s.name} ({s.ayahs} آية)", callback_data=f"q:play:{rid}:{s.number}")
    kb.adjust(2)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"q:surahs:{rid}:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"q:surahs:{rid}:{page + 1}"))
    kb.row(*nav)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data=f"q:reciter:{rid}:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(
        f"📜 <b>سور {html.escape(reciter.name_ar)}</b>\nاختر السورة للاستماع:",
        reply_markup=kb.as_markup(),
    )


async def _notify_audio_failure(callback: CallbackQuery, text: str) -> None:
    """الـ callback أُجيب قبل التجهيز، فالتنبيه لن يظهر؛ نرسل رسالة في المحادثة."""
    try:
        await callback.message.answer(f"⚠️ {text}")
    except Exception:  # noqa: BLE001
        pass


async def _send_surah_audio(callback: CallbackQuery, session: AsyncSession, db_user, rid: int, surah_number: int) -> None:
    reciter = await session.get(Reciter, rid)
    info = SURAH_BY_NUMBER.get(surah_number)
    if reciter is None or info is None:
        await callback.answer("السورة أو القارئ غير متاح.", show_alert=True)
        return
    if not is_surah_available(reciter.slug, surah_number):
        await callback.answer("هذه السورة غير متوفرة في هذا الإصدار.", show_alert=True)
        return
    try:
        url = await quran_service.resolve_surah_audio(reciter, surah_number)
    except HttpError as exc:
        await callback.answer(f"{exc}", show_alert=True)
        return
    db_user.last_surah = surah_number
    prefs = dict(db_user.settings_json or {})
    prefs["last_reciter_id"] = rid
    db_user.settings_json = prefs
    await record_event(session, db_user.id, "listen", reciter.name_ar)

    style = _style_label(reciter)
    caption = f"📖 <b>سورة {info.name}</b>\n🎙️ {html.escape(reciter.name_ar)} — {style}"
    kb = InlineKeyboardBuilder()
    kb.button(text="❤️ المفضلة", callback_data=f"q:fav:{rid}:{surah_number}")
    numbers = available_surahs(reciter.slug)
    pos = numbers.index(surah_number)
    if pos + 1 < len(numbers):
        kb.button(text="⏭️ السورة التالية", callback_data=f"q:play:{rid}:{numbers[pos + 1]}")
    if pos > 0:
        kb.button(text="⏮️ السورة السابقة", callback_data=f"q:play:{rid}:{numbers[pos - 1]}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="📜 قائمة السور", callback_data=f"q:surahs:{rid}:{pos // SURAH_PAGE_SIZE}"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    status_msg = None
    local_path: Path | None = None

    # نغلق مؤشر الانتظار قبل تجهيز الصوت: ضغط تلاوة طويلة قد يستغرق دقائق،
    # وردّ الـ callback بعدها يصبح قديمًا فيرفضه تيليجرام، فيظهر تنبيه خطأ
    # كاذب رغم أن التلاوة وصلت فعلًا.
    await callback.answer()

    # معرّف ملف من إرسال سابق: الطلب الثاني فوري بلا ffmpeg ولا رفع.
    cached_file_id = await audio_cache.get_file_id(session, reciter.slug, surah_number)
    if cached_file_id:
        try:
            await callback.message.answer_audio(
                audio=cached_file_id,
                title=f"سورة {info.name}",
                performer=reciter.name_ar,
                caption=caption,
                reply_markup=kb.as_markup(),
            )
            return
        except TelegramBadRequest as exc:
            # معرّف لم يعد صالحًا (حُذف الملف من خوادم تيليجرام): ننساه ونعيد التجهيز.
            logger.warning(
                "cached file_id rejected reciter=%s surah=%s: %s", reciter.slug, surah_number, exc
            )
            await audio_cache.forget_file_id(session, reciter.slug, surah_number)

    try:
        size = await actions_service._head_size(url)
        if size is not None and size > actions_service.SAFE_AUDIO_BYTES:
            try:
                status_msg = await callback.message.answer(
                    "⏳ التلاوة كاملة وطويلة الحجم — جارٍ تجهيزها وإرسالها، انتظر لحظات…"
                )
            except Exception:  # noqa: BLE001
                status_msg = None
        source, local_path, _compressed = await actions_service.prepare_audio_source(url)
        audio_input = (
            FSInputFile(str(source), filename=f"surah_{surah_number}_{reciter.slug}.mp3")
            if isinstance(source, Path)
            else source
        )
        sent = await callback.message.answer_audio(
            audio=audio_input,
            title=f"سورة {info.name}",
            performer=reciter.name_ar,
            caption=caption,
            reply_markup=kb.as_markup(),
        )
        file_id = getattr(getattr(sent, "audio", None), "file_id", None)
        if file_id:
            await audio_cache.save_file_id(session, reciter.slug, surah_number, file_id, size)
    except actions_service.AudioPrepError as exc:
        # سبب مفهوم للمستخدم بدل الخطأ العام (مثلًا أداة ضغط غير متوفرة)
        logger.warning("audio prep failed reciter=%s surah=%s: %s", reciter.slug, surah_number, exc)
        await _notify_audio_failure(callback, f"{exc}")
    except TelegramBadRequest as exc:
        logger.warning("telegram rejected audio reciter=%s surah=%s: %s", reciter.slug, surah_number, exc)
        detail = str(exc).lower()
        if "too big" in detail or "large" in detail:
            text = (
                "التلاوة أكبر من حد تيليجرام (50 ميجابايت) حتى بعد الضغط. "
                "جرّب سورة أقصر من قائمة السور."
            )
        else:
            text = "تعذّر إرسال الملف الصوتي، حاول مرة أخرى بعد قليل."
        await _notify_audio_failure(callback, text)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to send surah audio reciter=%s surah=%s", reciter.slug, surah_number)
        await _notify_audio_failure(callback, "تعذّر إرسال الملف الصوتي، حاول مرة أخرى بعد قليل.")
    finally:
        actions_service._cleanup_local(local_path)
        if status_msg is not None:
            try:
                await status_msg.delete()
            except Exception:  # noqa: BLE001
                pass


@router.callback_query(F.data.startswith("q:play:"))
async def quran_play(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    _, _, rid, surah_s = callback.data.split(":")
    await _send_surah_audio(callback, session, db_user, int(rid), int(surah_s))


@router.callback_query(F.data.startswith("q:fav:"))
async def quran_fav_surah(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    _, _, rid, surah_s = callback.data.split(":")
    rid, surah_number = int(rid), int(surah_s)
    info = SURAH_BY_NUMBER.get(surah_number)
    reciter = await session.get(Reciter, rid)
    if info is None or reciter is None:
        await callback.answer("غير متاح.", show_alert=True)
        return
    item_id = f"{rid}:{surah_number}"
    fav = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id,
                Favorite.item_type == "surah",
                Favorite.item_id == item_id,
            )
        )
    ).scalar_one_or_none()
    if fav:
        await session.delete(fav)
        await callback.answer("أُزيلت من المفضلة.")
    else:
        session.add(Favorite(
            user_id=db_user.id,
            item_type="surah",
            item_id=item_id,
            title=f"سورة {info.name} — {reciter.name_ar}",
            meta={"reciter_id": rid, "surah": surah_number},
        ))
        await callback.answer("أُضيفت إلى المفضلة ❤️")


@router.callback_query(F.data == "q:last")
async def quran_last(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    info = SURAH_BY_NUMBER.get(db_user.last_surah or 1)
    prefs = db_user.settings_json or {}
    rid = prefs.get("last_reciter_id")
    reciter = await session.get(Reciter, rid) if rid else None
    if reciter is None:
        reciter = (
            await session.execute(
                select(Reciter).where(Reciter.is_active.is_(True)).order_by(Reciter.sort_order).limit(1)
            )
        ).scalar_one_or_none()
    kb = InlineKeyboardBuilder()
    if reciter and info:
        kb.button(text=f"▶️ متابعة سورة {info.name}", callback_data=f"q:play:{reciter.id}:{info.number}")
        text = (
            f"⏯️ <b>آخر استماع</b>\n\n"
            f"السورة: سورة {info.name}\n"
            f"القارئ: {html.escape(reciter.name_ar)}"
        )
    else:
        text = "لم تستمع إلى شيء بعد. اختر قارئًا للبدء."
    kb.row(*nav_kb("m:quran"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "q:search_reciter")
async def quran_search_reciter_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(QuranStates.search_reciter)
    await callback.message.edit_text(
        "🔎 اكتب اسم القارئ الذي تبحث عنه (مثال: الحصري، المنشاوي، العفاسي):",
        reply_markup=back_home("m:quran"),
    )


@router.message(QuranStates.search_reciter, F.text)
async def quran_search_reciter_do(message: Message, session: AsyncSession, state: FSMContext) -> None:
    await state.clear()
    query = message.text.strip()
    rows = (
        await session.execute(
            select(Reciter)
            .where(
                Reciter.is_active.is_(True),
                or_(Reciter.name_ar.ilike(f"%{query}%"), Reciter.name_en.ilike(f"%{query}%")),
            )
            .order_by(Reciter.sort_order)
            .limit(10)
        )
    ).scalars().all()
    if not rows:
        await message.answer("لم أجد قارئًا بهذا الاسم. جرّب كتابة جزء من الاسم.", reply_markup=back_home("m:quran"))
        return
    kb = InlineKeyboardBuilder()
    for r in rows:
        kb.button(text=f"🎙️ {r.name_ar}", callback_data=f"q:reciter:{r.id}:0")
    kb.adjust(1)
    kb.row(*nav_kb("m:quran"))
    await message.answer(f"نتائج البحث عن «{html.escape(query)}»:", reply_markup=kb.as_markup())


@router.callback_query(F.data == "q:search_surah")
async def quran_search_surah_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(QuranStates.search_surah)
    await callback.message.edit_text(
        "🔎 اكتب اسم السورة أو رقمها (مثال: الكهف، 18):",
        reply_markup=back_home("m:quran"),
    )


@router.message(QuranStates.search_surah, F.text)
async def quran_search_surah_do(message: Message, session: AsyncSession) -> None:
    query = message.text.strip()
    results = quran_service.search_surahs(query)
    if not results:
        await message.answer("لم أجد سورة بهذا الاسم أو الرقم.", reply_markup=back_home("m:quran"))
        return
    kb = InlineKeyboardBuilder()
    reciters = (
        await session.execute(
            select(Reciter).where(Reciter.is_active.is_(True)).order_by(Reciter.sort_order).limit(8)
        )
    ).scalars().all()
    text_lines = ["🔎 <b>نتائج البحث</b>"]
    for s in results[:5]:
        text_lines.append(f"• سورة {s.name} — {s.ayahs} آية ({s.revelation})")
    for s in results[:1]:
        text_lines.append("\nاختر قارئًا للاستماع:")
        for r in reciters:
            kb.button(text=f"🎙️ {r.name_ar}", callback_data=f"q:play:{r.id}:{s.number}")
    kb.adjust(2)
    kb.row(*nav_kb("m:quran"))
    await message.answer("\n".join(text_lines), reply_markup=kb.as_markup())
