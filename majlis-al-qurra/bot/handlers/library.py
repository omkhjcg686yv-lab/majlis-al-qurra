"""المكتبة الإسلامية: كتب، تفسير، حديث، عقيدة، فقه، سيرة، تجويد، صوتيات..."""
from __future__ import annotations

import html
import math

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Book, Favorite
from bot.keyboards.common import back_home, nav_kb
from bot.services.stats_service import record_event

router = Router(name="library")

LIBRARY_CATEGORIES: list[str] = [
    "كتب التفسير",
    "كتب الحديث",
    "كتب العقيدة",
    "كتب الفقه",
    "السيرة النبوية",
    "قصص الأنبياء",
    "قصص الصحابة",
    "كتب التجويد",
    "علوم القرآن",
    "المكتبة الصوتية",
    "المحاضرات",
    "الدروس",
    "الخطب",
    "الدورات التعليمية",
]

PAGE_SIZE = 6
READ_CHARS = 3400


class LibraryStates(StatesGroup):
    search = State()


def _categories() -> list[str]:
    return LIBRARY_CATEGORIES


@router.callback_query(F.data == "m:library")
async def library_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "library")
    kb = InlineKeyboardBuilder()
    for idx, cat in enumerate(_categories()):
        count = (
            await session.execute(
                select(func.count(Book.id)).where(Book.is_active.is_(True), Book.category == cat)
            )
        ).scalar_one()
        kb.button(text=f"{cat} ({count})", callback_data=f"lb:cat:{idx}:0")
    kb.adjust(2)
    kb.button(text="🔍 بحث في المكتبة", callback_data="lb:search")
    kb.button(text="⭐ المفضلة", callback_data="h:favlist:0")
    kb.adjust(1)
    kb.row(*nav_kb("menu:main"))
    await callback.message.edit_text(
        "🎓 <b>المكتبة الإسلامية</b>\n\nاختر قسمًا لتصفح الكتب والمواد المتاحة:",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("lb:cat:"))
async def library_category(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    _, _, idx_s, page_s = callback.data.split(":")
    idx, page = int(idx_s), int(page_s)
    cats = _categories()
    if not (0 <= idx < len(cats)):
        await callback.message.edit_text("القسم غير موجود.", reply_markup=back_home("m:library"))
        return
    cat = cats[idx]
    total = (
        await session.execute(
            select(func.count(Book.id)).where(Book.is_active.is_(True), Book.category == cat)
        )
    ).scalar_one()
    kb = InlineKeyboardBuilder()
    if total == 0:
        text = f"🎓 <b>{cat}</b>\n\nلم تُضف كتب أو مواد في هذا القسم بعد. يمكن للمالك إضافتها من لوحة التحكم."
    else:
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page = max(0, min(page, pages - 1))
        books = (
            await session.execute(
                select(Book).where(Book.is_active.is_(True), Book.category == cat)
                .order_by(Book.id).offset(page * PAGE_SIZE).limit(PAGE_SIZE)
            )
        ).scalars().all()
        for b in books:
            author = f" — {b.author}" if b.author else ""
            kb.button(text=f"📘 {b.title}{author}", callback_data=f"lb:book:{b.id}")
        kb.adjust(1)
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"lb:cat:{idx}:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
        if page + 1 < pages:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"lb:cat:{idx}:{page + 1}"))
        kb.row(*nav)
        text = f"🎓 <b>{cat}</b>\nاختر كتابًا:"
    kb.row(InlineKeyboardButton(text="🔙 الأقسام", callback_data="m:library"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("lb:book:"))
async def library_book(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    book_id = int(callback.data.split(":")[2])
    book = await session.get(Book, book_id)
    if book is None or not book.is_active:
        await callback.answer("الكتاب غير متاح.", show_alert=True)
        return
    await record_event(session, db_user.id, "book_view", str(book.id))
    lines = [f"📘 <b>{html.escape(book.title)}</b>"]
    if book.author:
        lines.append(f"✍️ {html.escape(book.author)}")
    if book.category:
        lines.append(f"📂 {html.escape(book.category)}")
    if book.description:
        lines.append(f"\n{html.escape(book.description)}")
    fav = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id, Favorite.item_type == "book", Favorite.item_id == str(book.id)
            )
        )
    ).scalar_one_or_none()
    kb = InlineKeyboardBuilder()
    if book.content:
        kb.button(text="📖 قراءة", callback_data=f"lb:read:{book.id}:0")
    kb.button(text="⭐ إزالة من المفضلة" if fav else "⭐ إضافة للمفضلة", callback_data=f"lb:fav:{book.id}")
    if book.file_url:
        kb.button(text="⬇️ تحميل / فتح الملف", url=book.file_url)
    kb.button(text="🔙 رجوع", callback_data="m:library")
    kb.adjust(1)
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("lb:read:"))
async def library_read(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    _, _, book_id_s, page_s = callback.data.split(":")
    book_id, page = int(book_id_s), int(page_s)
    book = await session.get(Book, book_id)
    if book is None or not book.is_active or not book.content:
        await callback.answer("المحتوى غير متاح.", show_alert=True)
        return
    content = book.content
    pages = max(1, math.ceil(len(content) / READ_CHARS))
    page = max(0, min(page, pages - 1))
    chunk = content[page * READ_CHARS:(page + 1) * READ_CHARS]
    header = f"📘 <b>{html.escape(book.title)}</b> ({page + 1}/{pages})\n\n"
    text = header + html.escape(chunk)
    prefs = dict(db_user.settings_json or {})
    reading = dict(prefs.get("reading_progress") or {})
    reading[str(book.id)] = page
    prefs["reading_progress"] = reading
    db_user.settings_json = prefs
    kb = InlineKeyboardBuilder()
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ السابق", callback_data=f"lb:read:{book_id}:{page - 1}"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="التالي ➡️", callback_data=f"lb:read:{book_id}:{page + 1}"))
    if nav:
        kb.row(*nav)
    kb.row(InlineKeyboardButton(text="🔙 الكتاب", callback_data=f"lb:book:{book_id}"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    try:
        await callback.message.edit_text(text, reply_markup=kb.as_markup())
    except Exception:
        await callback.message.answer(text, reply_markup=kb.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith("lb:fav:"))
async def library_fav(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    book_id = int(callback.data.split(":")[2])
    book = await session.get(Book, book_id)
    if book is None:
        await callback.answer("الكتاب غير موجود.", show_alert=True)
        return
    existing = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id, Favorite.item_type == "book", Favorite.item_id == str(book_id)
            )
        )
    ).scalar_one_or_none()
    if existing:
        await session.delete(existing)
        await callback.answer("أُزيل من المفضلة.")
    else:
        session.add(Favorite(user_id=db_user.id, item_type="book", item_id=str(book_id), title=book.title))
        await callback.answer("أُضيف إلى المفضلة ⭐")
    await library_book(callback, session, db_user)


@router.callback_query(F.data == "lb:search")
async def library_search_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(LibraryStates.search)
    await callback.message.edit_text("🔍 اكتب كلمة من عنوان الكتاب أو المؤلف:", reply_markup=back_home("m:library"))


@router.message(LibraryStates.search, F.text)
async def library_search_do(message: Message, state: FSMContext, session: AsyncSession) -> None:
    q = message.text.strip()
    if len(q) < 2:
        await message.answer("اكتب كلمتين على الأقل للبحث.")
        return
    await state.clear()
    like = f"%{q}%"
    rows = (
        await session.execute(
            select(Book).where(
                Book.is_active.is_(True),
                or_(Book.title.ilike(like), Book.author.ilike(like), Book.description.ilike(like)),
            ).limit(12)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    if not rows:
        text = f"🔍 لا توجد نتائج لـ«{html.escape(q)}» في المكتبة."
    else:
        text = f"🔍 نتائج البحث عن «{html.escape(q)}»:"
        for b in rows:
            kb.button(text=f"📘 {b.title}", callback_data=f"lb:book:{b.id}")
        kb.adjust(1)
    kb.row(*nav_kb("m:library"))
    await message.answer(text, reply_markup=kb.as_markup())
