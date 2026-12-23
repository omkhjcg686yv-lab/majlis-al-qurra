"""لوحة المالك: إدارة المحتوى (إضافة/حذف القراء، التلاوات، الأذكار، الأحاديث، الكتب، الحرم)."""
from __future__ import annotations

import html
import math
from datetime import datetime

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.seed_adhkar import DHIKR_CATEGORIES
from bot.content.seed_hadith import HADITH_BOOKS
from bot.content.surahs import SURAHS
from bot.database.models import (
    Book,
    Dhikr,
    DhikrCategory,
    Hadith,
    HaramMedia,
    Recitation,
    Reciter,
)
from bot.handlers.admin.common import guard
from bot.handlers.library import LIBRARY_CATEGORIES
from bot.keyboards.admin import content_menu
from bot.security.audit import log_admin_action

router = Router(name="admin_content")

SOURCES = {
    "quran_com": "Quran.com (رقم القارئ)",
    "alquran_cloud": "AlQuran Cloud (معرّف النسخة)",
    "mp3quran": "MP3Quran (قالب رابط)",
}
STYLES = {"murattal": "مرتّل", "mujawwad": "مجوّد", "muallim": "معلّم"}
HARAM_KINDS = {"video": "فيديو", "live": "بث مباشر", "clip": "مقطع", "playlist": "قائمة تشغيل"}


class ContentStates(StatesGroup):
    # قارئ
    reciter_name_ar = State()
    reciter_name_en = State()
    reciter_edition = State()
    reciter_riwaya = State()
    # تلاوة
    recitation_reciter = State()
    recitation_surah = State()
    recitation_url = State()
    recitation_title = State()
    # ذكر
    dhikr_text = State()
    dhikr_source = State()
    dhikr_repeat = State()
    dhikr_explanation = State()
    # حديث
    hadith_number = State()
    hadith_narrator = State()
    hadith_text = State()
    hadith_grade = State()
    hadith_source = State()
    hadith_explanation = State()
    # كتاب
    book_title = State()
    book_author = State()
    book_description = State()
    book_content = State()
    book_file = State()
    # حرم
    haram_title = State()
    haram_url = State()
    haram_description = State()


def _back_kb(target: str = "adm:content") -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data=target))
    return kb


def _done_kb() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ إضافة المزيد", callback_data="adm:content")
    kb.button(text="🔙 لوحة المالك", callback_data="adm:home")
    kb.adjust(2)
    return kb


@router.callback_query(F.data == "adm:content")
async def admin_content(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    await callback.answer()
    counts = []
    for label, model in [
        ("القراء", Reciter), ("الأذكار", Dhikr), ("الأحاديث", Hadith),
        ("الكتب", Book), ("محتوى الحرم", HaramMedia),
    ]:
        c = (await session.execute(select(func.count(model.id)))).scalar_one()
        counts.append(f"{label}: {c}")
    await callback.message.edit_text(
        "📝 <b>إدارة المحتوى</b>\n\n" + " · ".join(counts) + "\n\nاختر الإجراء:",
        reply_markup=content_menu(),
    )


# ------------------------------------------------------------- reciter ----

@router.callback_query(F.data == "adm:content:reciter")
async def reciter_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    await callback.answer()
    await state.set_state(ContentStates.reciter_name_ar)
    await callback.message.edit_text("🎙️ <b>إضافة قارئ</b>\n1/5 — اكتب اسم القارئ بالعربية:", reply_markup=_back_kb().as_markup())


@router.message(ContentStates.reciter_name_ar, F.text)
async def reciter_name_ar(message: Message, state: FSMContext) -> None:
    val = message.text.strip()
    if len(val) < 2:
        await message.answer("اكتب اسمًا صحيحًا.")
        return
    await state.update_data(name_ar=val)
    await state.set_state(ContentStates.reciter_name_en)
    await message.answer("2/5 — اكتب الاسم بالإنجليزية:")


@router.message(ContentStates.reciter_name_en, F.text)
async def reciter_name_en(message: Message, state: FSMContext) -> None:
    val = message.text.strip()
    if len(val) < 2:
        await message.answer("اكتب الاسم بالإنجليزية.")
        return
    await state.update_data(name_en=val)
    kb = InlineKeyboardBuilder()
    for key, label in SOURCES.items():
        kb.button(text=label, callback_data=f"adm:src:{key}")
    kb.adjust(1)
    await message.answer("3/5 — اختر مصدر الصوت:", reply_markup=kb.as_markup())


@router.callback_query(ContentStates.reciter_name_en, F.data.startswith("adm:src:"))
async def reciter_source(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    source = callback.data.split(":")[2]
    if source not in SOURCES:
        return
    await state.update_data(source=source)
    await state.set_state(ContentStates.reciter_edition)
    hints = {
        "quran_com": "مثال: <code>2</code>",
        "alquran_cloud": "مثال: <code>ar.mustafaismail</code>",
        "mp3quran": "مثال: <code>https://cdn.mp3quran.net/audio/maher-muaiqly/r1/{surah:03d}.mp3</code>",
    }
    await callback.message.edit_text(
        f"4/5 — أرسل معرّف النسخة/القالب للمصدر {SOURCES[source]}:\n{hints[source]}",
        reply_markup=_back_kb().as_markup(),
    )


@router.message(ContentStates.reciter_edition, F.text)
async def reciter_edition(message: Message, state: FSMContext) -> None:
    val = message.text.strip()
    if len(val) < 1:
        return
    await state.update_data(edition=val)
    await state.set_state(ContentStates.reciter_riwaya)
    await message.answer("5/5 — اكتب الرواية (أو أرسل «حفص عن عاصم»):")


@router.message(ContentStates.reciter_riwaya, F.text)
async def reciter_riwaya(message: Message, state: FSMContext) -> None:
    riwaya = message.text.strip() or "حفص عن عاصم"
    await state.update_data(riwaya=riwaya[:80])
    kb = InlineKeyboardBuilder()
    for key, label in STYLES.items():
        kb.button(text=label, callback_data=f"adm:style:{key}")
    kb.adjust(1)
    await message.answer("اختر أسلوب التلاوة:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:style:"))
async def reciter_style(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    style = callback.data.split(":")[2]
    if style not in STYLES:
        await callback.answer("غير معروف.", show_alert=True)
        return
    data = await state.get_data()
    if "name_ar" not in data:
        await callback.answer("انتهت الجلسة. ابدأ من جديد.", show_alert=True)
        return
    await state.clear()
    slug = f"reciter_{int(datetime.now().timestamp())}"
    base = data["name_en"].lower().replace(" ", "_")[:40] or "reciter"
    slug = f"{base}_{int(datetime.now().timestamp())}"
    reciter = Reciter(
        slug=slug,
        name_ar=data["name_ar"],
        name_en=data["name_en"],
        source=data.get("source", "quran_com"),
        edition=data.get("edition", ""),
        riwaya=data.get("riwaya", "حفص عن عاصم"),
        style=style,
        audio_mode="surah",
        is_active=True,
        sort_order=100,
    )
    session.add(reciter)
    await session.flush()
    await log_admin_action(session, callback.from_user.id, "content_add_reciter", target_id=reciter.id,
                           details={"name": reciter.name_ar, "source": reciter.source})
    await callback.answer("✅ أُضيف القارئ.")
    await callback.message.edit_text(
        f"✅ أُضيف القارئ <b>{html.escape(reciter.name_ar)}</b> بنجاح.",
        reply_markup=_done_kb().as_markup(),
    )


# ---------------------------------------------------------- recitation ----

@router.callback_query(F.data == "adm:content:recitation")
async def recitation_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    await callback.answer()
    await state.set_state(ContentStates.recitation_reciter)
    await callback.message.edit_text(
        "🎵 <b>إضافة تلاوة (رابط صوت لسورة)</b>\n1/4 — أرسل رقم ID القارئ:",
        reply_markup=_back_kb().as_markup(),
    )


@router.message(ContentStates.recitation_reciter, F.text)
async def recitation_reciter(message: Message, state: FSMContext, session: AsyncSession) -> None:
    raw = message.text.strip()
    if not raw.isdigit():
        await message.answer("أرسل رقم ID القارئ.")
        return
    reciter = await session.get(Reciter, int(raw))
    if reciter is None:
        await message.answer("لا يوجد قارئ بهذا الرقم. جرّب رقمًا آخر.")
        return
    await state.update_data(reciter_id=reciter.id, reciter_name=reciter.name_ar)
    await state.set_state(ContentStates.recitation_surah)
    await message.answer(f"القارئ: {reciter.name_ar}\n2/4 — أرسل رقم السورة (1-114):")


@router.message(ContentStates.recitation_surah, F.text)
async def recitation_surah(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    raw = message.text.strip()
    if not raw.isdigit() or not (1 <= int(raw) <= 114):
        await message.answer("أرسل رقم سورة صحيح بين 1 و114.")
        return
    await state.update_data(surah=int(raw))
    await state.set_state(ContentStates.recitation_url)
    await message.answer("3/4 — أرسل رابط الصوت المباشر (mp3):")


@router.message(ContentStates.recitation_url, F.text)
async def recitation_url(message: Message, state: FSMContext) -> None:
    url = message.text.strip()
    if not url.startswith(("http://", "https://")):
        await message.answer("أرسل رابطًا يبدأ بـ http أو https.")
        return
    await state.update_data(audio_url=url)
    await state.set_state(ContentStates.recitation_title)
    await message.answer("4/4 — أرسل عنوان التلاوة (أو «-» لعنوان تلقائي):")


@router.message(ContentStates.recitation_title, F.text)
async def recitation_title(message: Message, state: FSMContext, session: AsyncSession) -> None:
    title = message.text.strip()
    data = await state.get_data()
    if title == "-" or not title:
        from bot.content.surahs import SURAH_BY_NUMBER
        s = SURAH_BY_NUMBER.get(data.get("surah", 1))
        title = f"سورة {s.name}" if s else "تلاوة"
    await state.clear()
    rec = Recitation(
        reciter_id=data["reciter_id"],
        surah_number=data["surah"],
        title=title[:200],
        audio_url=data["audio_url"],
        is_active=True,
    )
    session.add(rec)
    await session.flush()
    await log_admin_action(session, message.from_user.id, "content_add_recitation", target_id=rec.id)
    await message.answer(
        f"✅ أُضيفت تلاوة «{html.escape(title)}» للقارئ {html.escape(data.get('reciter_name', ''))}.",
        reply_markup=_done_kb().as_markup(),
    )


# --------------------------------------------------------------- dhikr ----

@router.callback_query(F.data == "adm:content:dhikr")
async def dhikr_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    await callback.answer()
    kb = InlineKeyboardBuilder()
    for cat in DHIKR_CATEGORIES:
        kb.button(text=f"{cat['icon']} {cat['title']}", callback_data=f"adm:dcat:{cat['key']}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:content"))
    await state.set_state(ContentStates.dhikr_text)
    await callback.message.edit_text("🌙 <b>إضافة ذكر</b>\nاختر التصنيف:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:dcat:"))
async def dhikr_category(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    await callback.answer()
    key = callback.data.split(":")[2]
    row = (
        await session.execute(select(DhikrCategory).where(DhikrCategory.key == key))
    ).scalar_one_or_none()
    if row is None:
        await callback.message.edit_text("التصنيف غير موجود.", reply_markup=_back_kb().as_markup())
        return
    await state.update_data(category_id=row.id, category_key=key)
    await state.set_state(ContentStates.dhikr_text)
    await callback.message.edit_text("أرسل نص الذكر:", reply_markup=_back_kb().as_markup())


@router.message(ContentStates.dhikr_text, F.text)
async def dhikr_text(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if "category_id" not in data:
        await message.answer("اختر التصنيف أولًا من /menu ثم لوحة المالك.")
        return
    await state.update_data(text=message.text.strip())
    await state.set_state(ContentStates.dhikr_source)
    await message.answer("أرسل المصدر (مثال: رواه البخاري):")


@router.message(ContentStates.dhikr_source, F.text)
async def dhikr_source(message: Message, state: FSMContext) -> None:
    await state.update_data(source=message.text.strip())
    await state.set_state(ContentStates.dhikr_repeat)
    await message.answer("أرسل عدد التكرار (1-1000):")


@router.message(ContentStates.dhikr_repeat, F.text)
async def dhikr_repeat(message: Message, state: FSMContext) -> None:
    raw = message.text.strip()
    if not raw.isdigit() or not (1 <= int(raw) <= 1000):
        await message.answer("أرسل رقمًا بين 1 و1000.")
        return
    await state.update_data(repeat_count=int(raw))
    await state.set_state(ContentStates.dhikr_explanation)
    await message.answer("أرسل الشرح أو الفضل (أو «-» لتخطيه):")


@router.message(ContentStates.dhikr_explanation, F.text)
async def dhikr_explanation(message: Message, state: FSMContext, session: AsyncSession) -> None:
    explanation = message.text.strip()
    if explanation == "-":
        explanation = ""
    data = await state.get_data()
    await state.clear()
    dhikr = Dhikr(
        category_id=data["category_id"],
        text=data["text"],
        source=data["source"],
        repeat_count=data["repeat_count"],
        explanation=explanation[:2000],
        is_active=True,
        sort_order=200,
    )
    session.add(dhikr)
    await session.flush()
    await log_admin_action(session, message.from_user.id, "content_add_dhikr", target_id=dhikr.id)
    await message.answer("✅ أُضيف الذكر.", reply_markup=_done_kb().as_markup())


# -------------------------------------------------------------- hadith ----

@router.callback_query(F.data == "adm:content:hadith")
async def hadith_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    await callback.answer()
    kb = InlineKeyboardBuilder()
    for i, book in enumerate(HADITH_BOOKS):
        kb.button(text=book, callback_data=f"adm:hbook:{i}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:content"))
    await state.set_state(ContentStates.hadith_number)
    await callback.message.edit_text("📜 <b>إضافة حديث</b>\nاختر الكتاب:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:hbook:"))
async def hadith_book(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    idx = int(callback.data.split(":")[2])
    if not (0 <= idx < len(HADITH_BOOKS)):
        return
    await state.update_data(book=HADITH_BOOKS[idx])
    await state.set_state(ContentStates.hadith_number)
    await callback.message.edit_text(f"الكتاب: {HADITH_BOOKS[idx]}\nأرسل رقم الحديث:", reply_markup=_back_kb().as_markup())


@router.message(ContentStates.hadith_number, F.text)
async def hadith_number(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if "book" not in data:
        return
    await state.update_data(number=message.text.strip()[:40])
    await state.set_state(ContentStates.hadith_narrator)
    await message.answer("أرسل الراوي (مثال: عمر بن الخطاب رضي الله عنه):")


@router.message(ContentStates.hadith_narrator, F.text)
async def hadith_narrator(message: Message, state: FSMContext) -> None:
    await state.update_data(narrator=message.text.strip()[:200])
    await state.set_state(ContentStates.hadith_text)
    await message.answer("أرسل نص الحديث (متحققًا منه قبل الإضافة):")


@router.message(ContentStates.hadith_text, F.text)
async def hadith_text(message: Message, state: FSMContext) -> None:
    await state.update_data(text=message.text.strip())
    await state.set_state(ContentStates.hadith_grade)
    await message.answer("أرسل درجة الحديث (مثال: صحيح — رواه البخاري ومسلم):")


@router.message(ContentStates.hadith_grade, F.text)
async def hadith_grade(message: Message, state: FSMContext) -> None:
    await state.update_data(grade=message.text.strip()[:200])
    await state.set_state(ContentStates.hadith_source)
    await message.answer("أرسل المصدر (اسم الكتاب):")


@router.message(ContentStates.hadith_source, F.text)
async def hadith_source(message: Message, state: FSMContext) -> None:
    await state.update_data(source=message.text.strip()[:200])
    await state.set_state(ContentStates.hadith_explanation)
    await message.answer("أرسل الشرح (أو «-» لتخطيه):")


@router.message(ContentStates.hadith_explanation, F.text)
async def hadith_explanation(message: Message, state: FSMContext, session: AsyncSession) -> None:
    explanation = message.text.strip()
    if explanation == "-":
        explanation = ""
    data = await state.get_data()
    await state.clear()
    hadith = Hadith(
        book=data["book"],
        number=data["number"],
        text=data["text"],
        narrator=data["narrator"],
        source=data["source"],
        grade=data["grade"],
        explanation=explanation[:3000],
        is_active=True,
    )
    session.add(hadith)
    await session.flush()
    await log_admin_action(session, message.from_user.id, "content_add_hadith", target_id=hadith.id)
    await message.answer("✅ أُضيف الحديث.", reply_markup=_done_kb().as_markup())


# ---------------------------------------------------------------- book ----

@router.callback_query(F.data == "adm:content:book")
async def book_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    await callback.answer()
    await state.set_state(ContentStates.book_title)
    await callback.message.edit_text("📚 <b>إضافة كتاب</b>\n1/6 — أرسل عنوان الكتاب:", reply_markup=_back_kb().as_markup())


@router.message(ContentStates.book_title, F.text)
async def book_title(message: Message, state: FSMContext) -> None:
    await state.update_data(title=message.text.strip()[:200])
    await state.set_state(ContentStates.book_author)
    await message.answer("2/6 — أرسل اسم المؤلف (أو «-»):")


@router.message(ContentStates.book_author, F.text)
async def book_author(message: Message, state: FSMContext) -> None:
    author = message.text.strip()
    await state.update_data(author="" if author == "-" else author[:200])
    kb = InlineKeyboardBuilder()
    for i, cat in enumerate(LIBRARY_CATEGORIES):
        kb.button(text=cat, callback_data=f"adm:bcat:{i}")
    kb.adjust(2)
    await message.answer("3/6 — اختر تصنيف الكتاب:", reply_markup=kb.as_markup())


@router.callback_query(ContentStates.book_author, F.data.startswith("adm:bcat:"))
async def book_category(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    idx = int(callback.data.split(":")[2])
    if not (0 <= idx < len(LIBRARY_CATEGORIES)):
        return
    await state.update_data(category=LIBRARY_CATEGORIES[idx])
    await state.set_state(ContentStates.book_description)
    await callback.message.edit_text("4/6 — أرسل وصفًا مختصرًا (أو «-»):")


@router.message(ContentStates.book_description, F.text)
async def book_description(message: Message, state: FSMContext) -> None:
    desc = message.text.strip()
    await state.update_data(description="" if desc == "-" else desc[:1000])
    await state.set_state(ContentStates.book_content)
    await message.answer("5/6 — ألصق نص الكتاب (أو «-» إذا كان صوتيًا/ملفًا):")


@router.message(ContentStates.book_content, F.text)
async def book_content(message: Message, state: FSMContext) -> None:
    content = message.text.strip()
    if content == "-":
        content = ""
    elif len(content) > 400_000:
        await message.answer("النص طويل جدًا (الحد 400 ألف حرف). يمكنك رفعه كملف رابط بدلًا من النص.")
        return
    await state.update_data(content=content)
    await state.set_state(ContentStates.book_file)
    await message.answer("6/6 — أرسل رابط ملف الكتاب أو الصوت (أو «-»):")


@router.message(ContentStates.book_file, F.text)
async def book_file(message: Message, state: FSMContext, session: AsyncSession) -> None:
    file_url = message.text.strip()
    if file_url == "-":
        file_url = ""
    elif not file_url.startswith(("http://", "https://")):
        await message.answer("أرسل رابطًا صحيحًا أو «-».")
        return
    data = await state.get_data()
    await state.clear()
    book = Book(
        title=data["title"],
        author=data.get("author", ""),
        category=data.get("category", LIBRARY_CATEGORIES[0]),
        description=data.get("description", ""),
        content=data.get("content", ""),
        file_url=file_url,
        is_active=True,
    )
    session.add(book)
    await session.flush()
    await log_admin_action(session, message.from_user.id, "content_add_book", target_id=book.id)
    await message.answer(f"✅ أُضيف كتاب «{html.escape(book.title)}».", reply_markup=_done_kb().as_markup())


# --------------------------------------------------------------- haram ----

@router.callback_query(F.data == "adm:content:haram")
async def haram_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    await callback.answer()
    await state.set_state(ContentStates.haram_title)
    await callback.message.edit_text("🕋 <b>إضافة محتوى الحرم المكي</b>\n1/4 — أرسل العنوان:", reply_markup=_back_kb().as_markup())


@router.message(ContentStates.haram_title, F.text)
async def haram_title(message: Message, state: FSMContext) -> None:
    await state.update_data(title=message.text.strip()[:200])
    kb = InlineKeyboardBuilder()
    for key, label in HARAM_KINDS.items():
        kb.button(text=label, callback_data=f"adm:hkind:{key}")
    kb.adjust(2)
    await message.answer("2/4 — اختر النوع:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:hkind:"))
async def haram_kind(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    kind = callback.data.split(":")[2]
    if kind not in HARAM_KINDS:
        return
    await state.update_data(kind=kind)
    await state.set_state(ContentStates.haram_url)
    await callback.message.edit_text("3/4 — أرسل رابط الفيديو/البث/القائمة (https://...):")


@router.message(ContentStates.haram_url, F.text)
async def haram_url(message: Message, state: FSMContext) -> None:
    url = message.text.strip()
    if not url.startswith(("http://", "https://")):
        await message.answer("أرسل رابطًا يبدأ بـ http أو https.")
        return
    await state.update_data(url=url)
    await state.set_state(ContentStates.haram_description)
    await message.answer("4/4 — أرسل وصفًا مختصرًا (أو «-»):")


@router.message(ContentStates.haram_description, F.text)
async def haram_description(message: Message, state: FSMContext, session: AsyncSession) -> None:
    desc = message.text.strip()
    data = await state.get_data()
    await state.clear()
    item = HaramMedia(
        title=data["title"],
        kind=data["kind"],
        url=data["url"],
        description="" if desc == "-" else desc[:1000],
        is_active=True,
        sort_order=100,
    )
    session.add(item)
    await session.flush()
    await log_admin_action(session, message.from_user.id, "content_add_haram", target_id=item.id)
    await message.answer("✅ أُضيف محتوى الحرم المكي.", reply_markup=_done_kb().as_markup())


# -------------------------------------------------------------- delete ----

DELETE_MODELS = {
    "reciter": (Reciter, "القارئ"),
    "dhikr": (Dhikr, "الذكر"),
    "hadith": (Hadith, "الحديث"),
    "book": (Book, "الكتاب"),
    "haram": (HaramMedia, "محتوى الحرم"),
}
DELETE_LABELS = {
    "reciter": "🎙️ حذف قارئ",
    "dhikr": "🌙 حذف ذكر",
    "hadith": "📜 حذف حديث",
    "book": "📚 حذف كتاب",
    "haram": "🕋 حذف محتوى الحرم",
}
DELETE_PAGE = 6


@router.callback_query(F.data == "adm:content:delete")
async def content_delete_menu(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    await callback.answer()
    kb = InlineKeyboardBuilder()
    for key, label in DELETE_LABELS.items():
        kb.button(text=label, callback_data=f"adm:dlist:{key}:0")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:content"))
    await callback.message.edit_text("🗑️ <b>حذف محتوى</b>\nاختر نوع المحتوى:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:dlist:"))
async def content_delete_list(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    await callback.answer()
    _, _, kind, page_s = callback.data.split(":")
    if kind not in DELETE_MODELS:
        return
    await _render_delete_list(callback.message, session, kind, int(page_s))


async def _render_delete_list(message, session: AsyncSession, kind: str, page: int) -> None:
    model, label = DELETE_MODELS[kind]
    total = (await session.execute(select(func.count(model.id)))).scalar_one()
    kb = InlineKeyboardBuilder()
    if total == 0:
        text = f"لا يوجد عناصر من نوع {label}."
    else:
        pages = max(1, math.ceil(total / DELETE_PAGE))
        page = max(0, min(page, pages - 1))
        rows = (
            await session.execute(
                select(model).order_by(model.id.desc()).offset(page * DELETE_PAGE).limit(DELETE_PAGE)
            )
        ).scalars().all()
        text = f"🗑️ <b>{label}</b> ({page + 1}/{pages})\nاختر عنصرًا لحذفه:"
        for r in rows:
            if kind == "reciter":
                title = r.name_ar
            elif kind == "dhikr":
                title = r.text[:50]
            elif kind == "hadith":
                title = f"{r.book} — {r.text[:40]}"
            elif kind == "book":
                title = r.title
            else:
                title = r.title
            kb.button(text=f"🗑️ {title}", callback_data=f"adm:del:{kind}:{r.id}:{page}")
        kb.adjust(1)
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"adm:dlist:{kind}:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
        if page + 1 < pages:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"adm:dlist:{kind}:{page + 1}"))
        kb.row(*nav)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:content:delete"))
    await message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:del:"))
async def content_delete_confirm(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    await callback.answer()
    _, _, kind, id_s, page = callback.data.split(":")
    if kind not in DELETE_MODELS:
        return
    model, label = DELETE_MODELS[kind]
    item = await session.get(model, int(id_s))
    if item is None:
        await callback.answer("العنصر غير موجود.", show_alert=True)
        return
    await callback.message.edit_text(
        f"⚠️ هل تريد حذف هذا العنصر من «{label}» نهائيًا؟\n\nمعرّفه: <code>{id_s}</code>",
        reply_markup=InlineKeyboardBuilder().row(
            InlineKeyboardButton(text="✅ نعم، احذف", callback_data=f"adm:dely:{kind}:{id_s}:{page}"),
            InlineKeyboardButton(text="↩️ إلغاء", callback_data=f"adm:dlist:{kind}:{page}"),
        ).as_markup(),
    )


@router.callback_query(F.data.startswith("adm:dely:"))
async def content_delete_do(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "content.manage"):
        return
    _, _, kind, id_s, page = callback.data.split(":")
    if kind not in DELETE_MODELS:
        return
    model, label = DELETE_MODELS[kind]
    item = await session.get(model, int(id_s))
    if item is None:
        await callback.answer("العنصر غير موجود.", show_alert=True)
        return
    if kind == "reciter":
        await session.execute(
            Recitation.__table__.delete().where(Recitation.reciter_id == item.id)
        )
    await session.delete(item)
    await log_admin_action(session, callback.from_user.id, f"content_delete_{kind}", target_id=int(id_s))
    await callback.answer(f"✅ حُذف من {label}.")
    await _render_delete_list(callback.message, session, kind, int(page))
