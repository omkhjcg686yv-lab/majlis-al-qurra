"""قسم الحديث الشريف."""
from __future__ import annotations

import html
import math
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.seed_hadith import HADITH_BOOKS
from bot.database.models import Favorite, Hadith
from bot.keyboards.common import back_home, nav_kb
from bot.services.arabic_search import normalize_arabic, normalized_column
from bot.services.stats_service import record_event

router = Router(name="hadith")

PAGE_SIZE = 6


class HadithStates(StatesGroup):
    search = State()


@router.callback_query(F.data == "m:hadith")
async def hadith_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "hadith")
    kb = InlineKeyboardBuilder()
    kb.button(text="📚 كتب الحديث", callback_data="h:books:0")
    kb.button(text="📜 حديث اليوم", callback_data="h:today")
    kb.button(text="🔎 البحث عن حديث", callback_data="h:search")
    kb.button(text="❤️ المفضلة", callback_data="h:favlist:0")
    kb.adjust(2)
    kb.row(*nav_kb("menu:main"))
    count = (await session.execute(select(func.count(Hadith.id)).where(Hadith.is_active.is_(True)))).scalar_one()
    text = (
        "📜 <b>الحديث الشريف</b>\n\n"
        "مكتبة حديثية منظمة من الصحيح والسنن والمسانيد. "
        "كل حديث معزوٌّ إلى مصدره ودرجته — ولا يُعرض حديث بلا مصدر.\n\n"
        f"عدد الأحاديث المتاحة: <b>{count}</b>"
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("h:books:"))
async def hadith_books(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    per = 12
    pages = max(1, math.ceil(len(HADITH_BOOKS) / per))
    page = max(0, min(page, pages - 1))
    chunk = HADITH_BOOKS[page * per:(page + 1) * per]
    counts = dict(
        (
            await session.execute(
                select(Hadith.book, func.count(Hadith.id))
                .where(Hadith.is_active.is_(True))
                .group_by(Hadith.book)
            )
        ).all()
    )
    kb = InlineKeyboardBuilder()
    for book in chunk:
        kb.button(text=f"📚 {book} ({counts.get(book, 0)})", callback_data=f"h:book:{book}:0")
    kb.adjust(1)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"h:books:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"h:books:{page + 1}"))
    kb.row(*nav)
    kb.row(*nav_kb("m:hadith"))
    await callback.message.edit_text("📚 <b>كتب الحديث</b>\nاختر الكتاب:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("h:book:"))
async def hadith_book_view(callback: CallbackQuery, session: AsyncSession) -> None:
    parts = callback.data.split(":")
    page = int(parts[-1])
    book = ":".join(parts[2:-1])
    total = (
        await session.execute(
            select(func.count(Hadith.id)).where(Hadith.book == book, Hadith.is_active.is_(True))
        )
    ).scalar_one()
    if total == 0:
        await callback.answer()
        kb = InlineKeyboardBuilder()
        kb.row(*nav_kb("h:books:0"))
        await callback.message.edit_text(
            f"📚 <b>{html.escape(book)}</b>\n\nلا توجد أحاديث مضافة من هذا الكتاب بعد. "
            "يمكن للمالك إضافة أحاديث موثقة من لوحة التحكم.",
            reply_markup=kb.as_markup(),
        )
        return
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    rows = (
        await session.execute(
            select(Hadith).where(Hadith.book == book, Hadith.is_active.is_(True))
            .order_by(Hadith.id).offset(page * PAGE_SIZE).limit(PAGE_SIZE)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    for h in rows:
        preview = h.text[:50].replace("\n", " ") + ("…" if len(h.text) > 50 else "")
        kb.button(text=f"📜 {preview}", callback_data=f"h:item:{h.id}")
    kb.adjust(1)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"h:book:{book}:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"h:book:{book}:{page + 1}"))
    kb.row(*nav)
    kb.row(InlineKeyboardButton(text="🔙 الكتب", callback_data="h:books:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(
        f"📚 <b>{html.escape(book)}</b> — {total} حديث\nاختر حديثًا:",
        reply_markup=kb.as_markup(),
    )


async def _send_hadith_item(callback_or_message, session: AsyncSession, db_user, hid: int, edit: bool, callback: CallbackQuery | None = None) -> None:
    h = await session.get(Hadith, hid)
    if h is None or not h.is_active:
        if callback:
            await callback.answer("الحديث غير متاح.", show_alert=True)
        return
    text = f"📜 <b>{html.escape(h.book)}</b>\n\n"
    text += f"«{html.escape(h.text)}»\n\n"
    if h.narrator:
        text += f"👤 الراوي: {html.escape(h.narrator)}\n"
    text += f"📚 المصدر: {html.escape(h.source)}\n"
    if h.number:
        text += f"🔢 رقم الحديث: {html.escape(h.number)}\n"
    if h.grade:
        text += f"⭐ الدرجة: {html.escape(h.grade)}\n"
    if h.explanation:
        text += f"\n💡 {html.escape(h.explanation)}"
    fav = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id, Favorite.item_type == "hadith", Favorite.item_id == str(hid)
            )
        )
    ).scalar_one_or_none()
    kb = InlineKeyboardBuilder()
    kb.button(text="💔 إزالة من المفضلة" if fav else "❤️ المفضلة", callback_data=f"h:fav:{hid}")
    kb.button(text="📤 مشاركة", callback_data=f"h:share:{hid}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data=f"h:book:{h.book}:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    if edit:
        await callback_or_message.edit_text(text, reply_markup=kb.as_markup())
    else:
        await callback_or_message.answer(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("h:item:"))
async def hadith_item(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    hid = int(callback.data.split(":")[2])
    await record_event(session, db_user.id, "hadith_view", str(hid))
    await _send_hadith_item(callback.message, session, db_user, hid, edit=True, callback=callback)
    await callback.answer()


@router.callback_query(F.data.startswith("h:fav:"))
async def hadith_fav(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    hid = int(callback.data.split(":")[2])
    h = await session.get(Hadith, hid)
    if h is None:
        await callback.answer("الحديث غير متاح.", show_alert=True)
        return
    fav = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id, Favorite.item_type == "hadith", Favorite.item_id == str(hid)
            )
        )
    ).scalar_one_or_none()
    if fav:
        await session.delete(fav)
        await callback.answer("أُزيل من المفضلة.")
    else:
        session.add(Favorite(
            user_id=db_user.id, item_type="hadith", item_id=str(hid),
            title=h.text[:60], meta={"text": h.text, "source": h.source},
        ))
        await callback.answer("أُضيف إلى المفضلة ❤️")
    await _send_hadith_item(callback.message, session, db_user, hid, edit=True, callback=callback)


@router.callback_query(F.data.startswith("h:share:"))
async def hadith_share(callback: CallbackQuery, session: AsyncSession) -> None:
    hid = int(callback.data.split(":")[2])
    h = await session.get(Hadith, hid)
    if h is None:
        await callback.answer("الحديث غير متاح.", show_alert=True)
        return
    await callback.message.answer(
        f"📜 «{html.escape(h.text)}»\n\n👤 {html.escape(h.narrator or '')}\n📚 {html.escape(h.source)}\n— مجلس القراء"
    )
    await callback.answer("نُسخت الرسالة للمشاركة.")


@router.callback_query(F.data == "h:today")
async def hadith_today(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    # لا نحمّل الجدول كله في الذاكرة: عدّ ثم صف واحد بالإزاحة (المكتبة 41 ألف حديث)
    total = (
        await session.execute(select(func.count(Hadith.id)).where(Hadith.is_active.is_(True)))
    ).scalar_one()
    if not total:
        await callback.message.edit_text("لا توجد أحاديث متاحة حاليًا.", reply_markup=back_home("m:hadith"))
        return
    day_index = (datetime.now(timezone.utc).date() - datetime(2024, 1, 1).date()).days
    offset = day_index % total
    h = (
        await session.execute(
            select(Hadith)
            .where(Hadith.is_active.is_(True))
            .order_by(Hadith.id)
            .offset(offset)
            .limit(1)
        )
    ).scalars().first()
    if h is None:
        await callback.message.edit_text("لا توجد أحاديث متاحة حاليًا.", reply_markup=back_home("m:hadith"))
        return
    await _send_hadith_item(callback.message, session, db_user, h.id, edit=True)


@router.callback_query(F.data == "h:favlist:0")
async def hadith_favlist(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    rows = (
        await session.execute(
            select(Favorite).where(Favorite.user_id == db_user.id, Favorite.item_type == "hadith")
            .order_by(Favorite.id.desc()).limit(10)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    if not rows:
        text = "❤️ لا توجد أحاديث في المفضلة بعد."
    else:
        text = "❤️ <b>الأحاديث المفضلة</b>"
        for fav in rows:
            kb.button(text=f"📜 {fav.title[:50]}", callback_data=f"h:item:{fav.item_id}")
    kb.adjust(1)
    kb.row(*nav_kb("m:hadith"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "h:search")
async def hadith_search_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(HadithStates.search)
    await callback.message.edit_text("🔎 اكتب كلمة من نص الحديث أو اسم الراوي:", reply_markup=back_home("m:hadith"))


@router.message(HadithStates.search, F.text)
async def hadith_search_do(message: Message, session: AsyncSession, state: FSMContext) -> None:
    await state.clear()
    query = message.text.strip()
    # النصوص المخزّنة مشكَّلة (حَدَّثَنَا…)، والمستخدم يكتب بلا تشكيل، فنقارن بعد
    # إزالة التشكيل من الطرفين. لا نحمّل أكثر من عشر نتائج مهما كان حجم المكتبة.
    needle = normalize_arabic(query)
    rows = (
        await session.execute(
            select(Hadith).where(
                Hadith.is_active.is_(True),
                or_(
                    normalized_column(Hadith.text).like(f"%{needle}%"),
                    normalized_column(Hadith.narrator).like(f"%{needle}%"),
                    normalized_column(Hadith.book).like(f"%{needle}%"),
                ),
            ).order_by(Hadith.id).limit(10)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    if not rows:
        await message.answer("لم أجد أحاديث مطابقة. جرّب كلمة أخرى.", reply_markup=back_home("m:hadith"))
        return
    lines = [f"🔎 <b>نتائج البحث عن «{html.escape(query)}»</b>\n"]
    for h in rows:
        preview = h.text[:90] + ("…" if len(h.text) > 90 else "")
        lines.append(f"• {html.escape(preview)}\n  <i>{html.escape(h.book)}</i>")
        kb.button(text=f"📜 {h.book}: {h.text[:40]}…", callback_data=f"h:item:{h.id}")
    kb.adjust(1)
    kb.row(*nav_kb("m:hadith"))
    await message.answer("\n".join(lines), reply_markup=kb.as_markup())
