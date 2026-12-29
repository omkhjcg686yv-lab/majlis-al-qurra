"""قسم «المزيد»: 44 إضافة عملية (قرآن، أذكار، عبادات، أدوات شخصية، مواقيت)."""
from __future__ import annotations

import asyncio
import copy
import html
import math
import os
import random
import re
from datetime import date, datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.extras import (
    ARTICLES,
    ASMA,
    DAILY_DUAS,
    HISN_DUAS,
    LISTS,
    PROPHET_DUA_REFS,
    RUQYAH_REFS,
    SHORT_DUAS,
)
from bot.content.surahs import SURAH_BY_NUMBER, SURAHS
from bot.database.models import (
    DailyWird,
    PointsEntry,
    Dhikr,
    Favorite,
    Hadith,
    Khatma,
    Reciter,
    TasbihCounter,
)
from bot.keyboards.common import nav_kb
from bot.services import daily_question, points_service, prayer_service, quran_service, wird_service
from bot.services.card_service import CardError, render_ayah_card, render_certificate
from bot.services.http import HttpError
from bot.services.stats_service import record_event

router = Router(name="extras")

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


class ExtrasStates(StatesGroup):
    tafsir = State()
    translate = State()
    card = State()
    hifz = State()
    zakat = State()
    asma_search = State()
    add_item = State()


HUB_PAGES: list[list[tuple[str, str]]] = [
    [
        ("❓ سؤال اليوم", "x:daily"),
        ("🌅 آية اليوم", "x:ayah"),
        ("📖 تفسير آية", "x:tafsir"),
        ("🌐 ترجمة آية", "x:translate"),
        ("🖼️ بطاقة آية كصورة", "x:card"),
        ("🏆 مسابقة القرآن", "x:quiz"),
        ("🧠 تدريب الحفظ", "x:hifz"),
        ("🎲 تلاوة عشوائية", "x:random_recitation"),
        ("🤲 أدعية الأنبياء", "x:pduas:0"),
        ("🛡️ الرقية الشرعية", "x:ruqyah:0"),
        ("📚 أحكام التجويد", "x:art:tajweed:0"),
        ("ℹ️ معلومات السور", "x:surahs:0"),
    ],
    [
        ("✨ أسماء الله الحسنى", "x:asma:0"),
        ("🔎 البحث في الأسماء", "x:asma_search"),
        ("🛡️ حصن المسلم", "x:art:hisn:0"),
        ("📜 قصص الأنبياء", "x:art:prophets:0"),
        ("🕌 السيرة النبوية", "x:art:seerah:0"),
        ("🌟 صحابة رسول الله ﷺ", "x:art:sahaba:0"),
        ("🌷 أمهات المؤمنين", "x:art:mothers:0"),
        ("🌙 رمضان: خطة وعبادات", "x:art:ramadan:0"),
        ("🕋 الحج والعمرة", "x:art:hajj:0"),
        ("🕌 الطهارة والصلاة", "x:art:taharah:0"),
        ("🌙 أحكام الصيام", "x:art:sawm:0"),
    ],
    [
        ("❓ أسئلة شائعة عن الإسلام", "x:art:faq:0"),
        ("🌱 خطوات المسلم الجديد", "x:art:newmuslim:0"),
        ("🤲 أدعية قصيرة جامعة", "x:shortduas:0"),
        ("🎲 دعاء عشوائي", "x:dua_random"),
        ("📜 حديث عشوائي", "x:hadith_random"),
        ("📿 ذكر عشوائي", "x:dhikr_random"),
        ("📍 موقعي: المواقيت والقبلة", "x:location"),
        ("🌙 إمساكية اليوم", "x:imsakiya"),
        ("📅 تقويم الصلاة 7 أيام", "x:calendar"),
        ("🗓️ التاريخ الهجري", "x:hijri"),
        ("💰 حاسبة الزكاة", "x:zakat"),
    ],
    [
        ("🕌 متابعة الصلوات الخمس", "x:ptracker"),
        ("🌙 تتبع الصيام", "x:fasting"),
        ("🔥 تحدي 40 يومًا", "x:dhikr40"),
        ("📿 عدّاد الاستغفار", "x:counter:istighfar"),
        ("🤍 الصلاة على النبي ﷺ", "x:counter:salawat"),
        ("🤲 دفتر أدعيتي", "x:list:duas"),
        ("📝 دفتر تدبراتي", "x:list:notes"),
        ("🎯 أهدافي", "x:list:goals"),
        ("✅ مهامي الإيمانية", "x:list:tasks"),
        ("🏅 شهادة إنجازي", "x:cert"),
        ("📊 إحصائياتي الإيمانية", "x:stats"),
        ("🏅 إنجازاتي", "x:badges"),
    ],
]


def _prefs(db_user) -> dict:
    return copy.deepcopy(db_user.settings_json or {})


def _save_prefs(db_user, prefs: dict) -> None:
    db_user.settings_json = prefs


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _footer(back: str = "x:home:0") -> list[InlineKeyboardButton]:
    return [
        InlineKeyboardButton(text="🔙 رجوع", callback_data=back),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    ]


def _back_to_more(cb_data: str = "x:home:0") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(*_footer(cb_data))
    return kb.as_markup()


def _esc(value: str) -> str:
    return html.escape(value or "")


async def _render_hub(callback: CallbackQuery, page: int) -> None:
    page = max(0, min(page, len(HUB_PAGES) - 1))
    kb = InlineKeyboardBuilder()
    for title, cb in HUB_PAGES[page]:
        kb.button(text=title, callback_data=cb)
    kb.adjust(2)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"x:home:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{len(HUB_PAGES)}", callback_data="noop"))
    if page + 1 < len(HUB_PAGES):
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"x:home:{page + 1}"))
    kb.row(*nav)
    kb.row(InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    text = (
        "✨ <b>المزيد — إضافات مجلس القراء</b>\n\n"
        "44 إضافة عملية في القرآن والتفسير والأذكار والعبادات والأدوات الشخصية.\n"
        "استخدم الأسهم لتصفح الصفحات، وكل زر يعمل فعليًا."
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "m:more")
async def extras_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "more")
    await _render_hub(callback, 0)


@router.callback_query(F.data.startswith("x:home:"))
async def extras_hub_page(callback: CallbackQuery) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    await _render_hub(callback, page)


# ────────────────────────────── المحتوى الثابت ──────────────────────────────

def _parse_ref(raw: str) -> tuple[int, int] | None:
    text = raw.translate(AR_DIGITS)
    m = re.search(r"(\d+)\s*[:：/،,\-\s]\s*(\d+)", text)
    if not m:
        m = re.search(r"(\d+)", text)
        if not m:
            return None
        return None
    surah, ayah = int(m.group(1)), int(m.group(2))
    info = SURAH_BY_NUMBER.get(surah)
    if info is None or not (1 <= ayah <= info.ayahs):
        return None
    return surah, ayah


@router.callback_query(F.data.startswith("x:art:"))
async def extras_article(callback: CallbackQuery) -> None:
    await callback.answer()
    _, _, key, page_s = callback.data.split(":")
    page = int(page_s)
    if key in ARTICLES:
        item = ARTICLES[key]
        pages = item["pages"]
        page = max(0, min(page, len(pages) - 1))
        text = pages[page]
        kb = InlineKeyboardBuilder()
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"x:art:{key}:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{len(pages)}", callback_data="noop"))
        if page + 1 < len(pages):
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"x:art:{key}:{page + 1}"))
        kb.row(*nav)
        kb.row(*_footer())
        await callback.message.edit_text(text, reply_markup=kb.as_markup())
        return
    if key in LISTS:
        item = LISTS[key]
        entries = item["items"]
        per_page = 3 if key == "hisn" else 1
        total_pages = max(1, math.ceil(len(entries) / per_page))
        page = max(0, min(page, total_pages - 1))
        chunk = entries[page * per_page:(page + 1) * per_page]
        lines = [f"{item['icon']} <b>{_esc(item['title'])}</b>\n"]
        for idx, e in enumerate(chunk, page * per_page + 1):
            lines.append(f"<b>{idx}. {_esc(e['title'])}</b>\n{_esc(e['text'])}")
            if e.get("source"):
                lines.append(f"<i>📚 {_esc(e['source'])}</i>")
            lines.append("")
        kb = InlineKeyboardBuilder()
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"x:art:{key}:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"x:art:{key}:{page + 1}"))
        kb.row(*nav)
        kb.row(*_footer())
        await callback.message.edit_text("\n".join(lines).strip(), reply_markup=kb.as_markup())
        return
    await callback.answer("المحتوى غير متاح.", show_alert=True)


@router.callback_query(F.data.startswith("x:asma:"))
async def extras_asma(callback: CallbackQuery) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    per_page = 16
    total_pages = max(1, math.ceil(len(ASMA) / per_page))
    page = max(0, min(page, total_pages - 1))
    chunk = ASMA[page * per_page:(page + 1) * per_page]
    lines = ["✨ <b>أسماء الله الحسنى</b>\n"]
    for i, (name, meaning) in enumerate(chunk, page * per_page + 1):
        lines.append(f"{i}. <b>{_esc(name)}</b> — {_esc(meaning)}")
    lines.append("\n<i>العلم عند الله، وهذه الأسماء من الحديث المشهور في تعدادها.</i>")
    kb = InlineKeyboardBuilder()
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"x:asma:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"x:asma:{page + 1}"))
    kb.row(*nav)
    kb.row(InlineKeyboardButton(text="🔎 بحث في الأسماء", callback_data="x:asma_search"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    kb.row(InlineKeyboardButton(text="🔙 المزيد", callback_data="x:home:1"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data == "x:asma_search")
async def extras_asma_search_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(ExtrasStates.asma_search)
    await callback.message.edit_text(
        "🔎 اكتب كلمة للبحث في أسماء الله الحسنى ومعانيها (مثل: رحيم، غفور، ملك):",
        reply_markup=_back_to_more("x:asma:0"),
    )


@router.message(ExtrasStates.asma_search, F.text)
async def extras_asma_search_do(message: Message, state: FSMContext) -> None:
    q = message.text.strip()
    await state.clear()
    if not q:
        await message.answer("اكتب كلمة للبحث.", reply_markup=_back_to_more("x:asma:0"))
        return
    matches = [(n, m) for n, m in ASMA if q in n or q in m]
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔎 بحث آخر", callback_data="x:asma_search"),
           InlineKeyboardButton(text="✨ الأسماء", callback_data="x:asma:0"))
    kb.row(InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    if not matches:
        await message.answer(f"لم أجد اسمًا يطابق «{_esc(q)}». جرّب كلمة أخرى.", reply_markup=kb.as_markup())
        return
    lines = [f"✨ <b>نتائج البحث عن «{_esc(q)}»</b>\n"]
    for n, m in matches[:25]:
        lines.append(f"• <b>{_esc(n)}</b> — {_esc(m)}")
    await message.answer("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("x:surahs:"))
async def extras_surahs(callback: CallbackQuery) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    per_page = 12
    total_pages = math.ceil(len(SURAHS) / per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = SURAHS[page * per_page:(page + 1) * per_page]
    lines = ["ℹ️ <b>معلومات سور القرآن الكريم</b>\n"]
    for s in chunk:
        lines.append(f"• <b>{s.number}. {_esc(s.name)}</b> — {s.ayahs} آية — {_esc(s.revelation)}")
    kb = InlineKeyboardBuilder()
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"x:surahs:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"x:surahs:{page + 1}"))
    kb.row(*nav)
    kb.row(*_footer())
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


def _surah_name(no: int) -> str:
    info = SURAH_BY_NUMBER.get(no)
    return info.name if info else str(no)


@router.callback_query(F.data.startswith("x:ruqyah:"))
async def extras_ruqyah(callback: CallbackQuery) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    per_page = 4
    total_pages = max(1, math.ceil(len(RUQYAH_REFS) / per_page))
    page = max(0, min(page, total_pages - 1))
    refs = RUQYAH_REFS[page * per_page:(page + 1) * per_page]

    async def _get(ref: str):
        try:
            s, a = map(int, ref.split(":"))
            verse = await quran_service.get_ayah(s, a)
            return ref, verse
        except Exception:  # noqa: BLE001
            return ref, None

    results = await asyncio.gather(*[_get(r) for r in refs])
    lines = ["🛡️ <b>الرقية الشرعية من القرآن الكريم</b>\n"]
    for ref, verse in results:
        s, a = map(int, ref.split(":"))
        if verse:
            lines.append(f"﴿{verse['text']}﴾\n<small>[{_surah_name(s)}: {a}]</small>\n")
        else:
            lines.append(f"تعذّر جلب نص [{_surah_name(s)}: {a}] حاليًا.\n")
    lines.append("<i>تُقرأ الرقية على المريض بيقين وتوكل على الله، والرقية سبب لا يُغني عن مراجعة الطبيب.</i>")
    kb = InlineKeyboardBuilder()
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"x:ruqyah:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"x:ruqyah:{page + 1}"))
    kb.row(*nav)
    kb.row(*_footer())
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("x:pduas:"))
async def extras_prophet_duas(callback: CallbackQuery) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    per_page = 4
    total_pages = max(1, math.ceil(len(PROPHET_DUA_REFS) / per_page))
    page = max(0, min(page, total_pages - 1))
    chunk = PROPHET_DUA_REFS[page * per_page:(page + 1) * per_page]

    async def _get(item):
        ref, label = item
        try:
            s, a = map(int, ref.split(":"))
            verse = await quran_service.get_ayah(s, a)
            return ref, label, verse
        except Exception:  # noqa: BLE001
            return ref, label, None

    results = await asyncio.gather(*[_get(x) for x in chunk])
    lines = ["🤲 <b>أدعية الأنبياء من القرآن الكريم</b>\n"]
    for ref, label, verse in results:
        s, a = map(int, ref.split(":"))
        lines.append(f"<b>{_esc(label)}</b>")
        if verse:
            lines.append(f"﴿{verse['text']}﴾\n<small>[{_surah_name(s)}: {a}]</small>\n")
        else:
            lines.append(f"تعذّر جلب نص [{_surah_name(s)}: {a}] حاليًا.\n")
    kb = InlineKeyboardBuilder()
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"x:pduas:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"x:pduas:{page + 1}"))
    kb.row(*nav)
    kb.row(*_footer())
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("x:shortduas:"))
async def extras_short_duas(callback: CallbackQuery) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    per_page = 3
    total_pages = max(1, math.ceil(len(SHORT_DUAS) / per_page))
    page = max(0, min(page, total_pages - 1))
    chunk = SHORT_DUAS[page * per_page:(page + 1) * per_page]
    lines = ["🤲 <b>أدعية قصيرة جامعة</b>\n"]
    for e in chunk:
        lines.append(f"<b>{_esc(e['title'])}</b>\n{_esc(e['text'])}\n<i>📚 {_esc(e['source'])}</i>\n")
    kb = InlineKeyboardBuilder()
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"x:shortduas:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"x:shortduas:{page + 1}"))
    kb.row(*nav)
    kb.row(*_footer())
    await callback.message.edit_text("\n".join(lines).strip(), reply_markup=kb.as_markup())


# ────────────────────────────── القرآن والأحاديث ──────────────────────────────

async def _send_daily_ayah(message: Message, edit: bool = False) -> None:
    surah = random.choice(SURAHS)
    ayah = random.randint(1, surah.ayahs)
    try:
        verse = await quran_service.get_ayah(surah.number, ayah)
    except HttpError:
        verse = None
    kb = InlineKeyboardBuilder()
    kb.button(text="🔄 آية أخرى", callback_data="x:ayah")
    if verse:
        kb.button(text="📖 تفسيرها", callback_data=f"x:tafsir_of:{surah.number}:{ayah}")
        kb.button(text="🖼️ بطاقة", callback_data=f"x:card_of:{surah.number}:{ayah}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 المزيد", callback_data="x:home:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    if verse:
        text = (
            f"🌅 <b>آية اليوم</b>\n\n"
            f"﴿{verse['text']}﴾\n\n"
            f"📖 سورة {_esc(surah.name)} — الآية {ayah}"
        )
    else:
        text = "⚠️ تعذّر جلب الآية من المصدر حاليًا. حاول مرة أخرى."
    if edit:
        await message.edit_text(text, reply_markup=kb.as_markup())
    else:
        await message.answer(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "x:ayah")
async def extras_ayah(callback: CallbackQuery) -> None:
    await callback.answer()
    await _send_daily_ayah(callback.message, edit=True)


@router.callback_query(F.data == "x:tafsir")
async def extras_tafsir_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(ExtrasStates.tafsir)
    await callback.message.edit_text(
        "📖 <b>تفسير آية</b>\n\nاكتب رقم السورة ورقم الآية بهذا الشكل: <code>2:255</code>\n"
        "مثال آخر: <code>18:10</code>",
        reply_markup=_back_to_more("x:home:0"),
    )


async def _tafsir_result(session: AsyncSession, surah: int, ayah: int) -> str:
    tafsir = await quran_service.get_tafsir(surah, ayah)
    verse = None
    try:
        verse = await quran_service.get_ayah(surah, ayah)
    except HttpError:
        verse = None
    lines = [f"📖 <b>تفسير سورة {_esc(_surah_name(surah))} — الآية {ayah}</b>\n"]
    if verse:
        lines.append(f"﴿{verse['text']}﴾\n")
    if tafsir:
        lines.append(f"<b>التفسير الميسر:</b>\n{_esc(tafsir)}")
    else:
        lines.append("⚠️ تعذّر جلب التفسير لهذه الآية حاليًا.")
    return "\n".join(lines)


def _result_kb(start_cb: str) -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text="🔄 آية أخرى", callback_data=start_cb)
    kb.row(InlineKeyboardButton(text="🔙 المزيد", callback_data="x:home:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    return kb


@router.message(ExtrasStates.tafsir, F.text)
async def extras_tafsir_do(message: Message, state: FSMContext, session: AsyncSession) -> None:
    parsed = _parse_ref(message.text)
    if parsed is None:
        await message.answer("صيغة غير صحيحة. اكتب مثلًا: <code>2:255</code>")
        return
    await state.clear()
    surah, ayah = parsed
    try:
        text = await _tafsir_result(session, surah, ayah)
    except Exception:  # noqa: BLE001
        text = "⚠️ تعذّر جلب التفسير حاليًا. حاول بعد قليل."
    await message.answer(text, reply_markup=_result_kb("x:tafsir").as_markup())


@router.callback_query(F.data.startswith("x:tafsir_of:"))
async def extras_tafsir_of(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer("جاري جلب التفسير…")
    _, _, s_s, a_s = callback.data.split(":")
    try:
        text = await _tafsir_result(session, int(s_s), int(a_s))
    except Exception:  # noqa: BLE001
        text = "⚠️ تعذّر جلب التفسير حاليًا."
    await callback.message.edit_text(text, reply_markup=_result_kb("x:tafsir").as_markup())


@router.callback_query(F.data == "x:translate")
async def extras_translate_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(ExtrasStates.translate)
    await callback.message.edit_text(
        "🌐 <b>ترجمة آية</b>\n\nاكتب رقم السورة ورقم الآية بهذا الشكل: <code>2:255</code>\n"
        "ستحصل على الترجمة الإنجليزية (Sahih International) مع نص الآية.",
        reply_markup=_back_to_more("x:home:0"),
    )


@router.message(ExtrasStates.translate, F.text)
async def extras_translate_do(message: Message, state: FSMContext) -> None:
    parsed = _parse_ref(message.text)
    if parsed is None:
        await message.answer("صيغة غير صحيحة. اكتب مثلًا: <code>2:255</code>")
        return
    await state.clear()
    surah, ayah = parsed
    try:
        verse = await quran_service.get_ayah(surah, ayah)
        tr = await quran_service.get_translation(surah, ayah)
    except Exception:  # noqa: BLE001
        verse, tr = None, None
    lines = [f"🌐 <b>سورة {_esc(_surah_name(surah))} — الآية {ayah}</b>\n"]
    if verse:
        lines.append(f"﴿{verse['text']}﴾\n")
    if tr:
        lines.append(f"<b>{_esc(tr['edition'])}:</b>\n{_esc(tr['text'])}")
    else:
        lines.append("⚠️ تعذّر جلب الترجمة حاليًا. حاول مرة أخرى.")
    await message.answer("\n".join(lines), reply_markup=_result_kb("x:translate").as_markup())


@router.callback_query(F.data == "x:card")
async def extras_card_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(ExtrasStates.card)
    await callback.message.edit_text(
        "🖼️ <b>بطاقة آية كصورة</b>\n\nاكتب رقم السورة ورقم الآية بهذا الشكل: <code>2:255</code>\n"
        "سأصمم لك بطاقة أنيقة جاهزة للمشاركة.",
        reply_markup=_back_to_more("x:home:0"),
    )


async def _send_ayah_card(message: Message, surah: int, ayah: int, edit: bool = False) -> None:
    try:
        verse = await quran_service.get_ayah(surah, ayah)
    except Exception:  # noqa: BLE001
        verse = None
    if not verse:
        await message.answer("⚠️ تعذّر جلب الآية حاليًا.", reply_markup=_back_to_more("x:home:0"))
        return
    path = None
    try:
        path = render_ayah_card(_surah_name(surah), surah, ayah, verse["text"])
        caption = f"🖼️ سورة {_esc(_surah_name(surah))} — الآية {ayah}\n— مجلس القراء"
        await message.answer_photo(FSInputFile(path), caption=caption)
    except CardError as exc:
        await message.answer(f"⚠️ {exc}")
    except Exception:  # noqa: BLE001
        await message.answer("⚠️ تعذّر توليد الصورة حاليًا. حاول مرة أخرى.")
    finally:
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass


@router.message(ExtrasStates.card, F.text)
async def extras_card_do(message: Message, state: FSMContext) -> None:
    parsed = _parse_ref(message.text)
    if parsed is None:
        await message.answer("صيغة غير صحيحة. اكتب مثلًا: <code>2:255</code>")
        return
    await state.clear()
    await _send_ayah_card(message, parsed[0], parsed[1])


@router.callback_query(F.data.startswith("x:card_of:"))
async def extras_card_of(callback: CallbackQuery) -> None:
    await callback.answer("جاري تصميم البطاقة…")
    _, _, s_s, a_s = callback.data.split(":")
    await _send_ayah_card(callback.message, int(s_s), int(a_s))


# ---------- مسابقة القرآن ----------

QUIZ_DAILY_AWARDS = 3


async def _award_quiz_points(session: AsyncSession, db_user, score: int) -> int:
    """نقاط المسابقة تدخل دفتر النقاط الحقيقي، بحد 3 مسابقات مكافأة في اليوم."""
    if score <= 0:
        return 0
    today = _today()
    count = (
        await session.execute(
            select(func.count(PointsEntry.id)).where(
                PointsEntry.user_id == db_user.id,
                PointsEntry.reason == "quiz",
                PointsEntry.note == today.isoformat(),
            )
        )
    ).scalar_one()
    if int(count) >= QUIZ_DAILY_AWARDS:
        return 0
    await points_service.add(session, db_user.id, int(score), "quiz", note=today.isoformat())
    return int(score)

def _build_quiz(count: int = 5) -> list[dict]:
    """مولّد الأسئلة مشترك مع سؤال اليوم (bot.services.daily_question)."""
    return daily_question.build_questions(count)


def _quiz_kb(session: dict, qidx: int) -> InlineKeyboardMarkup:
    q = session["questions"][qidx]
    kb = InlineKeyboardBuilder()
    letters = ["أ", "ب", "ج", "د"]
    for oi, opt in enumerate(q["options"]):
        kb.button(text=f"{letters[oi]}) {opt}", callback_data=f"x:quiz:a:{qidx}:{oi}")
    kb.adjust(2)
    return kb.as_markup()


def _quiz_question_text(session: dict, qidx: int) -> str:
    q = session["questions"][qidx]
    return (
        f"🏆 <b>مسابقة القرآن</b> — سؤال {qidx + 1}/{len(session['questions'])}\n"
        f"النقاط: {session.get('score', 0)}\n\n"
        f"❓ {_esc(q['prompt'])}"
    )


@router.callback_query(F.data == "x:quiz")
async def extras_quiz_start(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    questions = _build_quiz(5)
    quiz_session = {"questions": questions, "idx": 0, "score": 0}
    prefs = _prefs(db_user)
    prefs["quiz_session"] = quiz_session
    _save_prefs(db_user, prefs)
    await record_event(session, db_user.id, "quiz_start")
    await callback.message.edit_text(
        _quiz_question_text(quiz_session, 0),
        reply_markup=_quiz_kb(quiz_session, 0),
    )


@router.callback_query(F.data.startswith("x:quiz:a:"))
async def extras_quiz_answer(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    _, _, _, qidx_s, oi_s = callback.data.split(":")
    qidx, oi = int(qidx_s), int(oi_s)
    prefs = _prefs(db_user)
    quiz_session = prefs.get("quiz_session")
    if not quiz_session or quiz_session.get("idx") != qidx or qidx >= len(quiz_session.get("questions", [])):
        await callback.answer("انتهت هذه المسابقة. ابدأ مسابقة جديدة.", show_alert=True)
        return
    questions = quiz_session["questions"]
    q = questions[qidx]
    correct = oi == q["answer"]
    if correct:
        quiz_session["score"] = int(quiz_session.get("score", 0)) + 1
        await callback.answer("✅ إجابة صحيحة!")
    else:
        correct_text = q["options"][q["answer"]]
        await callback.answer(f"❌ الصحيح: {correct_text}", show_alert=True)
    next_idx = qidx + 1
    if next_idx >= len(questions):
        score = quiz_session["score"]
        prefs["quiz_session"] = None
        prefs["quiz_best"] = max(int(prefs.get("quiz_best", 0)), score)
        _save_prefs(db_user, prefs)
        awarded = await _award_quiz_points(session, db_user, score)
        balance = await points_service.balance(session, db_user.id)
        await record_event(session, db_user.id, "quiz_done", str(score))
        grade = "ممتاز! ما شاء الله 🌟" if score >= 4 else ("جيد جدًا، واصل 💪" if score >= 3 else "راجع وستتحسن بإذن الله 🌱")
        kb = InlineKeyboardBuilder()
        kb.button(text="🔁 مسابقة جديدة", callback_data="x:quiz")
        kb.row(InlineKeyboardButton(text="🔙 المزيد", callback_data="x:home:0"),
               InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
        await callback.message.edit_text(
            f"🏆 <b>انتهت المسابقة!</b>\n\nنتيجتك: <b>{score}/{len(questions)}</b>\n{grade}\n\n"
            f"💰 نقاطك الآن: {balance}"
            + (f" (+{awarded} من هذه المسابقة)" if awarded else " (لا نقاط جديدة اليوم)")
            + f"\n🏅 أفضل نتيجة: {prefs['quiz_best']}/5",
            reply_markup=kb.as_markup(),
        )
        return
    quiz_session["idx"] = next_idx
    prefs["quiz_session"] = quiz_session
    _save_prefs(db_user, prefs)
    await callback.message.edit_text(
        _quiz_question_text(quiz_session, next_idx),
        reply_markup=_quiz_kb(quiz_session, next_idx),
    )


# ---------- شهادة إنجاز ----------

CERT_MILESTONE = 3


async def _certificate_lines(session: AsyncSession, db_user) -> tuple[list[str], bool]:
    st = await _collect_stats(session, db_user)
    lines: list[str] = []
    # بلا رموز تعبيرية: خط الشهادة لا يحتوي رسومًا لها فتظهر مربعات فارغة
    if st["wird_streak"]:
        lines.append(f"سلسلة ورد متواصلة: {st['wird_streak']} يوم")
    if st["points"]:
        lines.append(f"رصيد النقاط: {st['points']} نقطة")
    if st["quiz_best"]:
        lines.append(f"أفضل نتيجة في المسابقة: {st['quiz_best']}/5")
    if st["khatma_pages"]:
        lines.append(f"صفحات قرأتها في ختماتك: {st['khatma_pages']}")
    earned = (
        st["wird_streak"] >= CERT_MILESTONE
        or st["quiz_best"] >= CERT_MILESTONE
        or st["points"] >= 10
    )
    return lines, earned


@router.callback_query(F.data == "x:cert")
async def extras_certificate(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    lines, earned = await _certificate_lines(session, db_user)
    if not earned:
        kb = InlineKeyboardBuilder()
        kb.row(
            InlineKeyboardButton(text="🌅 ورد اليوم", callback_data="ad:wird"),
            InlineKeyboardButton(text="❓ سؤال اليوم", callback_data="x:daily"),
        )
        kb.row(*_footer("x:home:3"))
        await callback.message.edit_text(
            "🏅 <b>شهادة الإنجاز</b>\n\n"
            "الشهادة تُفتح بعد أول إنجاز حقيقي: سلسلة ورد 3 أيام، أو نتيجة 3/5 في المسابقة، أو 10 نقاط.\n\n"
            "ابدأ بورд اليوم أو سؤال اليوم، وارجع هنا.",
            reply_markup=kb.as_markup(),
        )
        return
    name = " ".join(p for p in [db_user.first_name, db_user.last_name] if p) or "طالب العلم"
    today = datetime.now(timezone.utc).date()
    months = [
        "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
        "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
    ]
    stamp = f"{today.day} {months[today.month - 1]} {today.year}"
    path = None
    try:
        path = render_certificate(
            "شهادة إنجاز",
            name,
            lines,
            f"مجلس القراء · {stamp}",
        )
        await callback.message.answer_photo(
            FSInputFile(path), caption="🏅 شهادة إنجازك — شاركها مع من تحب."
        )
        await record_event(session, db_user.id, "certificate")
    except CardError:
        await callback.message.answer("⚠️ تعذّر توليد الشهادة حاليًا. حاول مرة أخرى.")
    finally:
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass


# ---------- سؤال اليوم ----------

_DAILY_LETTERS = ["أ", "ب", "ج", "د"]


def _daily_kb(options: list[str]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for oi, opt in enumerate(options):
        kb.button(text=f"{_DAILY_LETTERS[oi]}) {opt}", callback_data=f"x:daily:a:{oi}")
    kb.adjust(2)
    kb.row(
        InlineKeyboardButton(text="🔙 المزيد", callback_data="x:home:0"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    return kb.as_markup()


async def _render_daily(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    day = datetime.now(timezone.utc).date()
    question = daily_question.question_for(day)
    answer = await daily_question.answer_for(session, db_user.id, day)
    streak = await daily_question.correct_streak(session, db_user.id, day)
    total, correct = await daily_question.totals(session, db_user.id)
    lines = ["❓ <b>سؤال اليوم</b>", "", f"❓ {_esc(question['prompt'])}", ""]
    if answer is None:
        cfg = await daily_question.settings(session)
        reward = f" — إجابة صحيحة بـ {cfg['points']} نقاط" if cfg["points"] else ""
        lines.append(f"اختر إجابة واحدة، وعندك محاولة واحدة اليوم{reward}.")
        markup = _daily_kb(question["options"])
    else:
        chosen = (
            question["options"][answer.option]
            if 0 <= answer.option < len(question["options"])
            else "—"
        )
        lines.append(f"إجابتك: {_esc(chosen)}")
        if answer.correct:
            lines.append("✅ إجابة صحيحة، أحسنت.")
        else:
            lines.append(f"❌ الصحيح: {_esc(question['options'][question['answer']])}")
        lines += [
            "",
            f"🔥 سلسلة الإجابات الصحيحة: <b>{streak}</b> يوم",
            f"📊 حصيلتك: {correct} من {total} إجابة صحيحة",
            "",
            "سؤال جديد كل يوم بعد منتصف الليل بتوقيتك.",
        ]
        kb = InlineKeyboardBuilder()
        kb.row(
            InlineKeyboardButton(text="🏆 مسابقة القرآن", callback_data="x:quiz"),
            InlineKeyboardButton(text="🔙 المزيد", callback_data="x:home:0"),
        )
        kb.row(InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
        markup = kb.as_markup()
    await callback.message.edit_text("\n".join(lines), reply_markup=markup)


@router.callback_query(F.data == "x:daily")
async def extras_daily(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "daily_question_open")
    await _render_daily(callback, session, db_user)


@router.callback_query(F.data.startswith("x:daily:a:"))
async def extras_daily_answer(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    day = datetime.now(timezone.utc).date()
    try:
        option = int(callback.data.split(":")[3])
    except (IndexError, ValueError):
        option = -1
    answer, awarded = await daily_question.record_answer(session, db_user, day, option)
    if answer is None:
        await callback.answer("أجبت على سؤال اليوم بالفعل. سؤال جديد غدًا.", show_alert=True)
        return
    await record_event(session, db_user.id, "daily_question_answer", "1" if answer.correct else "0")
    if awarded:
        await callback.answer(f"✅ إجابة صحيحة! + {awarded} نقطة")
    elif answer.correct:
        await callback.answer("✅ إجابة صحيحة.")
    else:
        await callback.answer("❌ ليست الإجابة الصحيحة.")
    await _render_daily(callback, session, db_user)


# ---------- تدريب الحفظ ----------

@router.callback_query(F.data == "x:hifz")
async def extras_hifz_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(ExtrasStates.hifz)
    await callback.message.edit_text(
        "🧠 <b>تدريب الحفظ</b>\n\nاكتب رقم السورة التي تريد تدريب حفظها (1 - 114):\n"
        "ستظهر لك الآيات آيةً آية لتتلو ما تحفظه ثم تكشف التالية.",
        reply_markup=_back_to_more("x:home:0"),
    )


@router.message(ExtrasStates.hifz, F.text)
async def extras_hifz_do(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    raw = message.text.strip().translate(AR_DIGITS)
    if not raw.isdigit() or not (1 <= int(raw) <= 114):
        await message.answer("اكتب رقم سورة صحيحًا بين 1 و114.")
        return
    surah = int(raw)
    await state.clear()
    try:
        verse = await quran_service.get_ayah(surah, 1)
    except HttpError:
        verse = None
    if not verse:
        await message.answer("⚠️ تعذّر جلب الآية حاليًا. حاول مرة أخرى.")
        return
    prefs = _prefs(db_user)
    prefs["hifz"] = {"surah": surah, "idx": 1}
    _save_prefs(db_user, prefs)
    await record_event(session, db_user.id, "hifz", str(surah))
    info = SURAH_BY_NUMBER[surah]
    kb = InlineKeyboardBuilder()
    kb.button(text="➡️ أظهر الآية التالية", callback_data="x:hifz:next")
    kb.row(InlineKeyboardButton(text="🔙 المزيد", callback_data="x:home:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await message.answer(
        f"🧠 <b>سورة {_esc(info.name)}</b> — الآية 1/{info.ayahs}\n\n﴿{verse['text']}﴾",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "x:hifz:next")
async def extras_hifz_next(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    prefs = _prefs(db_user)
    hifz = prefs.get("hifz")
    if not hifz:
        await callback.message.edit_text(
            "🧠 ابدأ تدريب حفظ من جديد.", reply_markup=_back_to_more("x:home:0")
        )
        return
    surah = int(hifz["surah"])
    idx = int(hifz["idx"]) + 1
    info = SURAH_BY_NUMBER[surah]
    if idx > info.ayahs:
        prefs["hifz"] = None
        _save_prefs(db_user, prefs)
        kb = InlineKeyboardBuilder()
        kb.button(text="🔁 سورة أخرى", callback_data="x:hifz")
        kb.row(InlineKeyboardButton(text="🔙 المزيد", callback_data="x:home:0"),
               InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
        await callback.message.edit_text(
            f"✅ أتممت المرور على سورة {_esc(info.name)} — {info.ayahs} آية.\nثبّت حفظك بالمراجعة اليومية.",
            reply_markup=kb.as_markup(),
        )
        return
    try:
        verse = await quran_service.get_ayah(surah, idx)
    except HttpError:
        verse = None
    if not verse:
        await callback.answer("⚠️ تعذّر جلب الآية، حاول مرة أخرى.", show_alert=True)
        return
    prefs["hifz"] = {"surah": surah, "idx": idx}
    _save_prefs(db_user, prefs)
    kb = InlineKeyboardBuilder()
    if idx < info.ayahs:
        kb.button(text="➡️ أظهر الآية التالية", callback_data="x:hifz:next")
    else:
        kb.button(text="✅ إنهاء السورة", callback_data="x:hifz:next")
    kb.row(InlineKeyboardButton(text="🔙 المزيد", callback_data="x:home:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(
        f"🧠 <b>سورة {_esc(info.name)}</b> — الآية {idx}/{info.ayahs}\n\n﴿{verse['text']}﴾",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "x:random_recitation")
async def extras_random_recitation(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer("جاري اختيار تلاوة…")
    reciters = (
        await session.execute(select(Reciter).where(Reciter.is_active.is_(True)))
    ).scalars().all()
    if not reciters:
        await callback.message.answer("لا يوجد قراء متاحون حاليًا.")
        return
    reciter = random.choice(reciters)
    surah = random.choice(SURAHS)
    try:
        url = await quran_service.resolve_surah_audio(reciter, surah.number)
    except HttpError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    prefs = _prefs(db_user)
    prefs["last_reciter_id"] = reciter.id
    _save_prefs(db_user, prefs)
    db_user.last_surah = surah.number
    await record_event(session, db_user.id, "listen", reciter.name_ar)
    kb = InlineKeyboardBuilder()
    kb.button(text="🎲 تلاوة أخرى", callback_data="x:random_recitation")
    kb.row(InlineKeyboardButton(text="🔙 المزيد", callback_data="x:home:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    try:
        await callback.message.answer_audio(
            audio=url,
            title=f"سورة {surah.name}",
            performer=reciter.name_ar,
            caption=f"📖 <b>سورة {surah.name}</b>\n🎙️ {html.escape(reciter.name_ar)}",
            reply_markup=kb.as_markup(),
        )
    except Exception:  # noqa: BLE001
        await callback.message.answer("⚠️ تعذّر إرسال التلاوة حاليًا. حاول مرة أخرى.")


# ---------- محتوى عشوائي ----------

@router.callback_query(F.data == "x:dua_random")
async def extras_dua_random(callback: CallbackQuery) -> None:
    await callback.answer()
    d = random.choice(DAILY_DUAS)
    kb = InlineKeyboardBuilder()
    kb.button(text="🎲 دعاء آخر", callback_data="x:dua_random")
    kb.row(*_footer())
    await callback.message.edit_text(
        f"🤲 <b>{_esc(d['title'])}</b>\n\n{d['text']}\n\n<i>📚 {_esc(d['source'])}</i>",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "x:hadith_random")
async def extras_hadith_random(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    row = (
        await session.execute(
            select(Hadith).where(Hadith.is_active.is_(True)).order_by(func.random()).limit(1)
        )
    ).scalar_one_or_none()
    kb = InlineKeyboardBuilder()
    kb.button(text="🎲 حديث آخر", callback_data="x:hadith_random")
    kb.row(*_footer())
    if row is None:
        text = "📜 لا توجد أحاديث متاحة حاليًا."
    else:
        text = (
            f"📜 <b>{_esc(row.book)}</b>\n\n{_esc(row.text)}\n\n"
            + (f"👤 {_esc(row.narrator)}\n" if row.narrator else "")
            + f"📚 {_esc(row.source)}"
            + (f"\n🏷️ {_esc(row.grade)}" if row.grade else "")
        )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "x:dhikr_random")
async def extras_dhikr_random(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    row = (
        await session.execute(
            select(Dhikr).where(Dhikr.is_active.is_(True)).order_by(func.random()).limit(1)
        )
    ).scalar_one_or_none()
    kb = InlineKeyboardBuilder()
    kb.button(text="🎲 ذكر آخر", callback_data="x:dhikr_random")
    kb.row(*_footer())
    if row is None:
        text = "📿 لا توجد أذكار متاحة حاليًا."
    else:
        text = f"📿 <b>ذكر</b>\n\n{_esc(row.text)}\n\n"
        if row.repeat_count:
            text += f"🔁 {row.repeat_count} مرة\n"
        if row.source:
            text += f"📚 {_esc(row.source)}"
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


# ---------- الموقع والمواقيت ----------

def _format_timings_dict(timings: dict[str, str]) -> str:
    lines = []
    for key in ["Fajr", "Sunrise", "Dhuhr", "Asr", "Maghrib", "Isha"]:
        val = timings.get(key)
        if val:
            lines.append(f"• {prayer_service.PRAYER_LABELS[key]}: <b>{val}</b>")
    return "\n".join(lines)


@router.callback_query(F.data == "x:location")
async def extras_location_request(callback: CallbackQuery) -> None:
    await callback.answer()
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📍 إرسال موقعي", request_location=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
    await callback.message.answer(
        "📍 اضغط زر «إرسال موقعي» لتحديد مدينتك تلقائيًا، وحساب مواقيت الصلاة واتجاه القبلة."
        " (سيظهر زر مشاركة الموقع أسفل الشاشة)",
        reply_markup=kb,
    )


@router.message(F.location)
async def extras_location_received(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    await state.clear()
    loc = message.location
    lat, lon = float(loc.latitude), float(loc.longitude)
    geo = await prayer_service.reverse_geocode(lat, lon)
    city = geo.get("city") or "موقعي"
    country = geo.get("country") or ""
    timings_data = None
    try:
        timings_data = await prayer_service.fetch_timings_by_coords(lat, lon, db_user.calc_method, db_user.timezone)
    except HttpError:
        timings_data = None
    tz = (timings_data or {}).get("timezone") or db_user.timezone
    db_user.city = city[:64]
    db_user.country = country[:8]
    db_user.latitude = lat
    db_user.longitude = lon
    if timings_data and timings_data.get("timezone"):
        db_user.timezone = timings_data["timezone"]
    await record_event(session, db_user.id, "location_set", city)
    lines = [f"📍 <b>تم تحديد موقعك</b>\n🏙️ {_esc(city)}" + (f" — {_esc(geo.get('country_name', ''))}" if geo.get("country_name") else "")]
    if timings_data:
        hijri = timings_data.get("hijri") or {}
        if hijri.get("day"):
            lines.append(f"🗓️ {hijri.get('day')} {hijri.get('month_ar')} {hijri.get('year')} هـ")
        lines.append("")
        lines.append(_format_timings_dict(timings_data.get("timings") or {}))
        nxt = prayer_service.next_prayer(timings_data.get("timings") or {}, tz)
        if nxt:
            lines.append(f"\n⏳ الصلاة القادمة: <b>{nxt[0]}</b> بعد {nxt[2]}")
    else:
        lines.append("⚠️ تعذّر جلب المواقيت حاليًا، لكن حفظت موقعك ويمكنك المحاولة من قسم مواقيت الصلاة.")
    try:
        qibla = await prayer_service.fetch_qibla(lat, lon)
        dist = prayer_service.haversine_km(lat, lon, 21.4225, 39.8262)
        lines.append(f"\n🧭 اتجاه القبلة: <b>{prayer_service.qibla_description(qibla)}</b>")
        lines.append(f"📏 المسافة إلى مكة المكرمة: نحو <b>{dist:,.0f} كم</b>")
    except HttpError:
        pass
    kb = InlineKeyboardBuilder()
    kb.button(text="🕌 مواقيت الصلاة", callback_data="m:prayer")
    kb.row(*_footer())
    await message.answer("\n".join(lines), reply_markup=kb.as_markup())
    await message.answer("أُخفيت لوحة مشاركة الموقع.", reply_markup=ReplyKeyboardRemove())


@router.callback_query(F.data == "x:imsakiya")
async def extras_imsakiya(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.row(*_footer())
    try:
        data = await prayer_service.fetch_timings(
            db_user.city, db_user.country, db_user.calc_method, db_user.timezone
        )
    except HttpError as exc:
        await callback.message.edit_text(f"🌙 <b>إمساكية اليوم</b>\n\n⚠️ {exc}", reply_markup=kb.as_markup())
        return
    timings = data.get("timings") or {}
    hijri = data.get("hijri") or {}
    text = (
        f"🌙 <b>إمساكية اليوم — {_esc(db_user.city)}</b>\n"
        f"🗓️ {hijri.get('day', '')} {hijri.get('month_ar', '')} {hijri.get('year', '')} هـ\n\n"
        f"🌄 الإمساك (الفجر): <b>{timings.get('Fajr', '—')}</b>\n"
        f"🌅 الشروق: <b>{timings.get('Sunrise', '—')}</b>\n"
        f"☀️ الظهر: <b>{timings.get('Dhuhr', '—')}</b>\n"
        f"🌤️ العصر: <b>{timings.get('Asr', '—')}</b>\n"
        f"🌇 الإفطار (المغرب): <b>{timings.get('Maghrib', '—')}</b>\n"
        f"🌙 العشاء: <b>{timings.get('Isha', '—')}</b>\n\n"
        "💡 وقت الإمساك هو وقت الفجر في المواقيت المعتمدة، ووقت الإفطار هو المغرب."
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "x:calendar")
async def extras_calendar(callback: CallbackQuery, db_user) -> None:
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.row(*_footer())
    lat, lon = db_user.latitude, db_user.longitude
    if not lat or not lon:
        geo = await prayer_service.geocode_city(db_user.city, db_user.country)
        if geo:
            lat, lon = geo["latitude"], geo["longitude"]
    try:
        if lat and lon:
            days = await prayer_service.fetch_calendar(
                float(lat), float(lon), db_user.calc_method, db_user.timezone, days=7
            )
        else:
            days = []
    except HttpError as exc:
        await callback.message.edit_text(f"📅 <b>تقويم الصلاة</b>\n\n⚠️ {exc}", reply_markup=kb.as_markup())
        return
    if not days:
        await callback.message.edit_text(
            "📅 <b>تقويم الصلاة</b>\n\nحدّد مدينتك أولًا من قسم مواقيت الصلاة أو أرسل موقعك.",
            reply_markup=kb.as_markup(),
        )
        return
    lines = [f"📅 <b>تقويم الصلاة — {_esc(db_user.city)} (7 أيام)</b>\n"]
    for d in days:
        t = d.get("timings") or {}
        lines.append(
            f"<b>{_esc(d.get('readable') or d.get('gregorian'))}</b> — {_esc(d.get('hijri'))}\n"
            f"  الفجر {t.get('Fajr', '—')} · الظهر {t.get('Dhuhr', '—')} · "
            f"العصر {t.get('Asr', '—')} · المغرب {t.get('Maghrib', '—')} · العشاء {t.get('Isha', '—')}"
        )
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data == "x:hijri")
async def extras_hijri(callback: CallbackQuery, db_user) -> None:
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.row(*_footer())
    try:
        h = await prayer_service.fetch_hijri_today(db_user.timezone)
        text = (
            "🗓️ <b>التاريخ الهجري اليوم</b>\n\n"
            f"• الهجري: <b>{h['hijri_day']} {h['hijri_month']} {h['hijri_year']} هـ</b>\n"
            f"• اليوم: {h['weekday_ar']}\n"
            f"• الميلادي: {h['gregorian']}"
        )
    except HttpError as exc:
        text = f"🗓️ <b>التاريخ الهجري</b>\n\n⚠️ {exc}"
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


# ---------- حاسبة الزكاة ----------

@router.callback_query(F.data == "x:zakat")
async def extras_zakat_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(ExtrasStates.zakat)
    await callback.message.edit_text(
        "💰 <b>حاسبة الزكاة</b>\n\n"
        "أدخل المال النقدي والمدخرات التي حال عليها الحول (رقم فقط، مثال: <code>10000</code>).\n"
        "سأحسب 2.5% منها.\n\n"
        "<i>تنبيه: لا تجب الزكاة إلا إذا بلغ المال النصاب (ما يعادل 85 جرامًا من الذهب) وحال عليه الحول، "
        "وهذه الحاسبة مساعدة ولا تغني عن سؤال أهل العلم في الحالات الخاصة.</i>",
        reply_markup=_back_to_more("x:home:2"),
    )


@router.message(ExtrasStates.zakat, F.text)
async def extras_zakat_do(message: Message, state: FSMContext) -> None:
    raw = message.text.strip().translate(AR_DIGITS).replace(",", "").replace("،", "").replace(" ", "")
    try:
        amount = float(raw)
    except ValueError:
        await message.answer("اكتب مبلغًا صحيحًا بالأرقام، مثال: 10000")
        return
    if amount <= 0:
        await message.answer("اكتب مبلغًا أكبر من صفر.")
        return
    await state.clear()
    zakat = amount * 0.025
    kb = InlineKeyboardBuilder()
    kb.button(text="🔁 حساب مبلغ آخر", callback_data="x:zakat")
    kb.row(*_footer("x:home:2"))
    await message.answer(
        f"💰 <b>نتيجة حساب الزكاة</b>\n\n"
        f"المال: {amount:,.2f}\n"
        f"الزكاة الواجبة (2.5%): <b>{zakat:,.2f}</b>\n\n"
        "تأكد من بلوغ النصاب وحولان الحول.",
        reply_markup=kb.as_markup(),
    )


# ---------- أدوات العبادة الشخصية ----------

PRAYERS = [("fajr", "الفجر"), ("dhuhr", "الظهر"), ("asr", "العصر"), ("maghrib", "المغرب"), ("isha", "العشاء")]


def _ptracker_prefs(prefs: dict) -> dict:
    today_str = _today().isoformat()
    data = dict(prefs.get("prayer_tracker") or {})
    if data.get("date") != today_str:
        data = {"date": today_str, "done": []}
    return data


async def _render_ptracker(callback: CallbackQuery, db_user) -> None:
    prefs = _prefs(db_user)
    data = _ptracker_prefs(prefs)
    prefs["prayer_tracker"] = data
    _save_prefs(db_user, prefs)
    done = set(data.get("done") or [])
    kb = InlineKeyboardBuilder()
    for key, label in PRAYERS:
        mark = "✅" if key in done else "⬜"
        kb.button(text=f"{mark} {label}", callback_data=f"x:pt:t:{key}")
    kb.adjust(2)
    kb.row(*_footer("x:home:3"))
    text = (
        "🕌 <b>متابعة الصلوات الخمس</b>\n\n"
        f"اليوم: {_today().isoformat()}\n"
        f"أنجزت: <b>{len(done)}/5</b>\n\n"
        "اضغط على الصلاة لتسجيل أدائها أو التراجع."
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "x:ptracker")
async def extras_ptracker(callback: CallbackQuery, db_user) -> None:
    await callback.answer()
    await _render_ptracker(callback, db_user)


@router.callback_query(F.data.startswith("x:pt:t:"))
async def extras_ptracker_toggle(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    key = callback.data.split(":")[3]
    if key not in dict(PRAYERS):
        await callback.answer("غير معروف.", show_alert=True)
        return
    prefs = _prefs(db_user)
    data = _ptracker_prefs(prefs)
    done = list(data.get("done") or [])
    if key in done:
        done.remove(key)
    else:
        done.append(key)
        await record_event(session, db_user.id, "prayer_done", key)
    data["done"] = done
    prefs["prayer_tracker"] = data
    _save_prefs(db_user, prefs)
    await callback.answer("تم التحديث.")
    await _render_ptracker(callback, db_user)


async def _render_fasting(callback: CallbackQuery, db_user) -> None:
    prefs = _prefs(db_user)
    days = list(prefs.get("fasting_days") or [])
    today_str = _today().isoformat()
    is_today = today_str in days
    month_prefix = today_str[:7]
    month_count = sum(1 for d in days if str(d).startswith(month_prefix))
    kb = InlineKeyboardBuilder()
    kb.button(
        text="✅ سجلت صيام اليوم" if is_today else "🌙 سجّل صيام اليوم",
        callback_data="x:fasting:toggle",
    )
    kb.row(*_footer("x:home:3"))
    text = (
        "🌙 <b>تتبع الصيام</b>\n\n"
        f"حالة اليوم: {'صائم ✅' if is_today else 'لم يُسجَّل ⬜'}\n"
        f"أيام هذا الشهر: <b>{month_count}</b>\n"
        f"إجمالي الأيام المسجلة: <b>{len(days)}</b>\n\n"
        "💡 يُستحب صيام الاثنين والخميس والأيام البيض (13 و14 و15 هجريًا)."
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "x:fasting")
async def extras_fasting(callback: CallbackQuery, db_user) -> None:
    await callback.answer()
    await _render_fasting(callback, db_user)


@router.callback_query(F.data == "x:fasting:toggle")
async def extras_fasting_toggle(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    prefs = _prefs(db_user)
    days = list(prefs.get("fasting_days") or [])
    today_str = _today().isoformat()
    if today_str in days:
        days.remove(today_str)
        await callback.answer("أُلغي تسجيل اليوم.")
    else:
        days.append(today_str)
        await record_event(session, db_user.id, "fasting_day", today_str)
        await callback.answer("سُجّل صيام اليوم 🌙")
    prefs["fasting_days"] = days[-400:]
    _save_prefs(db_user, prefs)
    await _render_fasting(callback, db_user)


async def _render_dhikr40(callback: CallbackQuery, db_user) -> None:
    prefs = _prefs(db_user)
    data = dict(prefs.get("dhikr40") or {"last": "", "streak": 0, "total": 0})
    today_str = _today().isoformat()
    done_today = data.get("last") == today_str
    kb = InlineKeyboardBuilder()
    kb.button(
        text="✅ أنجزت ورد اليوم" if done_today else "🔥 سجّل إنجاز اليوم",
        callback_data="x:dhikr40:done",
    )
    kb.row(*_footer("x:home:3"))
    text = (
        "🔥 <b>تحدي 40 يومًا مع الذكر</b>\n\n"
        f"السلسلة الحالية: <b>{data.get('streak', 0)} يوم</b>\n"
        f"إجمالي الأيام: <b>{data.get('total', 0)}</b>\n"
        f"اليوم: {'تم التسجيل ✅' if done_today else 'بانتظار التسجيل ⬜'}\n\n"
        "واصل يوميًا ولو بأذكار قصيرة؛ القليل الدائم خير من الكثير المنقطع."
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "x:dhikr40")
async def extras_dhikr40(callback: CallbackQuery, db_user) -> None:
    await callback.answer()
    await _render_dhikr40(callback, db_user)


@router.callback_query(F.data == "x:dhikr40:done")
async def extras_dhikr40_done(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    prefs = _prefs(db_user)
    data = dict(prefs.get("dhikr40") or {"last": "", "streak": 0, "total": 0})
    today = _today()
    today_str = today.isoformat()
    if data.get("last") == today_str:
        await callback.answer("سجلت إنجاز اليوم بالفعل ✅")
        return
    yesterday = (today - timedelta(days=1)).isoformat()
    if data.get("last") == yesterday:
        data["streak"] = int(data.get("streak", 0)) + 1
    else:
        data["streak"] = 1
    data["last"] = today_str
    data["total"] = int(data.get("total", 0)) + 1
    prefs["dhikr40"] = data
    _save_prefs(db_user, prefs)
    await record_event(session, db_user.id, "dhikr40_done")
    await callback.answer(f"🔥 السلسلة: {data['streak']} يوم")
    await _render_dhikr40(callback, db_user)


COUNTERS = {
    "istighfar": ("📿 عدّاد الاستغفار", "أستغفر الله العظيم", "istighfar", 100),
    "salawat": ("🤍 الصلاة على النبي ﷺ", "اللهم صلِّ وسلم على نبينا محمد ﷺ", "salawat", 100),
}


def _counter_state(prefs: dict) -> dict:
    today_str = _today().isoformat()
    data = dict(prefs.get("quick_counters") or {})
    if data.get("date") != today_str:
        data = {"date": today_str, "counts": {}}
    return data


async def _render_counter(callback: CallbackQuery, db_user, key: str) -> None:
    title, text_dhikr, _, goal = COUNTERS.get(key, ("📿 عدّاد", "سبحان الله", key, 100))
    prefs = _prefs(db_user)
    data = _counter_state(prefs)
    prefs["quick_counters"] = data
    _save_prefs(db_user, prefs)
    count = int((data.get("counts") or {}).get(key, 0))
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ عدّ (+1)", callback_data=f"x:cnt:inc:{key}")
    kb.button(text="🔄 تصفير", callback_data=f"x:cnt:reset:{key}")
    kb.adjust(2)
    kb.row(*_footer("x:home:3"))
    progress = f"✅ أكملت هدف اليوم ({goal})!" if count >= goal else f"الهدف اليومي: {goal}"
    await callback.message.edit_text(
        f"{title}\n\n{text_dhikr}\n\nالعدّاد اليوم: <b>{count}</b>\n{progress}",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("x:counter:"))
async def extras_counter(callback: CallbackQuery, db_user) -> None:
    await callback.answer()
    await _render_counter(callback, db_user, callback.data.split(":")[2])


@router.callback_query(F.data.startswith("x:cnt:inc:"))
async def extras_counter_inc(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    key = callback.data.split(":")[3]
    prefs = _prefs(db_user)
    data = _counter_state(prefs)
    counts = dict(data.get("counts") or {})
    counts[key] = int(counts.get(key, 0)) + 1
    data["counts"] = counts
    prefs["quick_counters"] = data
    _save_prefs(db_user, prefs)
    await callback.answer(f"📿 {counts[key]}")
    await _render_counter(callback, db_user, key)


@router.callback_query(F.data.startswith("x:cnt:reset:"))
async def extras_counter_reset(callback: CallbackQuery, db_user) -> None:
    key = callback.data.split(":")[3]
    prefs = _prefs(db_user)
    data = _counter_state(prefs)
    counts = dict(data.get("counts") or {})
    counts[key] = 0
    data["counts"] = counts
    prefs["quick_counters"] = data
    _save_prefs(db_user, prefs)
    await callback.answer("أُعيد التصفير.")
    await _render_counter(callback, db_user, key)


# ---------- الدفاتر الشخصية ----------

LIST_CFG = {
    "duas": {"key": "user_duas", "title": "🤲 دفتر أدعيتي", "prompt": "اكتب الدعاء الذي تريد حفظه:", "toggle": False},
    "notes": {"key": "user_notes", "title": "📝 دفتر تدبراتي", "prompt": "اكتب الخاطرة أو التدبر الذي تريد حفظه:", "toggle": False},
    "goals": {"key": "user_goals", "title": "🎯 أهدافي", "prompt": "اكتب هدفك (مثال: إتمام حفظ جزء عمّ):", "toggle": True},
    "tasks": {"key": "user_tasks", "title": "✅ مهامي الإيمانية", "prompt": "اكتب المهمة (مثال: قراءة صفحة قرآن اليوم):", "toggle": True},
}


def _list_items(prefs: dict, kind: str) -> list[dict]:
    cfg = LIST_CFG[kind]
    raw = prefs.get(cfg["key"]) or []
    out = []
    for x in raw:
        if isinstance(x, dict):
            out.append(x)
        else:
            out.append({"text": str(x), "done": False})
    return out


async def _render_list(callback: CallbackQuery, db_user, kind: str) -> None:
    cfg = LIST_CFG[kind]
    prefs = _prefs(db_user)
    items = _list_items(prefs, kind)
    kb = InlineKeyboardBuilder()
    lines = [f"<b>{cfg['title']}</b>\n"]
    if not items:
        lines.append("لا يوجد شيء محفوظ بعد. اضغط زر الإضافة للبدء.")
    else:
        for i, item in enumerate(items):
            wrap = "✅" if cfg["toggle"] and item.get("done") else "•"
            text = item.get("text", "")
            short = text if len(text) <= 80 else text[:80] + "…"
            lines.append(f"{i + 1}. {wrap} {_esc(short)}")
            if cfg["toggle"]:
                kb.button(
                    text=("↩️ إلغاء" if item.get("done") else "✅ تم") + f" {i + 1}",
                    callback_data=f"x:tog:{kind}:{i}",
                )
            kb.button(text=f"🗑️ حذف {i + 1}", callback_data=f"x:del:{kind}:{i}")
        kb.adjust(2)
    kb.row(InlineKeyboardButton(text="➕ إضافة", callback_data=f"x:add:{kind}"))
    kb.row(*_footer("x:home:3"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("x:list:"))
async def extras_list(callback: CallbackQuery, db_user) -> None:
    await callback.answer()
    kind = callback.data.split(":")[2]
    if kind not in LIST_CFG:
        await callback.answer("القسم غير موجود.", show_alert=True)
        return
    await _render_list(callback, db_user, kind)


@router.callback_query(F.data.startswith("x:add:"))
async def extras_list_add_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    kind = callback.data.split(":")[2]
    if kind not in LIST_CFG:
        await callback.answer("القسم غير موجود.", show_alert=True)
        return
    await state.set_state(ExtrasStates.add_item)
    await state.update_data(kind=kind)
    await callback.message.edit_text(
        f"<b>{LIST_CFG[kind]['title']}</b>\n\n{LIST_CFG[kind]['prompt']}",
        reply_markup=_back_to_more(f"x:list:{kind}"),
    )


@router.message(ExtrasStates.add_item, F.text)
async def extras_list_add_do(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    data = await state.get_data()
    kind = data.get("kind")
    if kind not in LIST_CFG:
        await state.clear()
        await message.answer("انتهت العملية. اختر من المزيد.", reply_markup=_back_to_more())
        return
    text = message.text.strip()
    if not text:
        await message.answer("اكتب نصًا أولًا.")
        return
    if len(text) > 500:
        await message.answer("النص طويل جدًا، اختصره في 500 حرف أو أقل.")
        return
    await state.clear()
    prefs = _prefs(db_user)
    items = _list_items(prefs, kind)
    items.append({"text": text, "done": False})
    prefs[LIST_CFG[kind]["key"]] = items
    _save_prefs(db_user, prefs)
    await record_event(session, db_user.id, f"add_{kind}")
    kb = InlineKeyboardBuilder()
    kb.button(text="📂 عرض القائمة", callback_data=f"x:list:{kind}")
    kb.row(*_footer("x:home:3"))
    await message.answer(f"✅ تم حفظه في {LIST_CFG[kind]['title']}.", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("x:del:"))
async def extras_list_delete(callback: CallbackQuery, db_user) -> None:
    _, _, kind, idx_s = callback.data.split(":")
    if kind not in LIST_CFG:
        await callback.answer("القسم غير موجود.", show_alert=True)
        return
    try:
        idx = int(idx_s)
    except ValueError:
        await callback.answer("عنصر غير صالح.", show_alert=True)
        return
    prefs = _prefs(db_user)
    items = _list_items(prefs, kind)
    if not (0 <= idx < len(items)):
        await callback.answer("العنصر غير موجود.", show_alert=True)
        return
    items.pop(idx)
    prefs[LIST_CFG[kind]["key"]] = items
    _save_prefs(db_user, prefs)
    await callback.answer("🗑️ حُذف.")
    await _render_list(callback, db_user, kind)


@router.callback_query(F.data.startswith("x:tog:"))
async def extras_list_toggle(callback: CallbackQuery, db_user) -> None:
    _, _, kind, idx_s = callback.data.split(":")
    if kind not in LIST_CFG or not LIST_CFG[kind]["toggle"]:
        await callback.answer("غير مدعوم.", show_alert=True)
        return
    idx = int(idx_s)
    prefs = _prefs(db_user)
    items = _list_items(prefs, kind)
    if not (0 <= idx < len(items)):
        await callback.answer("العنصر غير موجود.", show_alert=True)
        return
    items[idx]["done"] = not bool(items[idx].get("done"))
    prefs[LIST_CFG[kind]["key"]] = items
    _save_prefs(db_user, prefs)
    await callback.answer("✅ تم" if items[idx]["done"] else "↩️ أُلغي")
    await _render_list(callback, db_user, kind)


# ---------- الإحصائيات والإنجازات ----------

async def _collect_stats(session: AsyncSession, db_user) -> dict:
    prefs = _prefs(db_user)
    tasbih_total = (
        await session.execute(
            select(func.coalesce(func.sum(TasbihCounter.total_count), 0)).where(
                TasbihCounter.user_id == db_user.id
            )
        )
    ).scalar_one()
    favorites = (
        await session.execute(select(func.count(Favorite.id)).where(Favorite.user_id == db_user.id))
    ).scalar_one()
    khatmas = (
        await session.execute(
            select(Khatma).where(Khatma.user_id == db_user.id, Khatma.is_active.is_(True))
        )
    ).scalars().all()
    khatma_pages = sum(k.current_page for k in khatmas)
    today_wird = (
        await session.execute(
            select(DailyWird).where(DailyWird.user_id == db_user.id, DailyWird.day == _today())
        )
    ).scalar_one_or_none()
    pt = _ptracker_prefs(prefs)
    return {
        "tasbih_total": int(tasbih_total or 0),
        "favorites": int(favorites or 0),
        "khatmas": len(khatmas),
        "khatma_pages": int(khatma_pages),
        "wird_done": today_wird.pages_done if today_wird else 0,
        "wird_target": today_wird.pages_target if today_wird else (db_user.wird_pages_target or 1),
        "points": await points_service.balance(session, db_user.id),
        "wird_streak": await wird_service.streak(session, db_user.id, _today()),
        "quiz_best": int(prefs.get("quiz_best", 0)),
        "fasting": len(prefs.get("fasting_days") or []),
        "dhikr40_streak": int((prefs.get("dhikr40") or {}).get("streak", 0)),
        "dhikr40_total": int((prefs.get("dhikr40") or {}).get("total", 0)),
        "prayers_today": len(set(pt.get("done") or [])),
        "duas": len(_list_items(prefs, "duas")),
        "notes": len(_list_items(prefs, "notes")),
        "goals": len(_list_items(prefs, "goals")),
        "tasks": len(_list_items(prefs, "tasks")),
    }


@router.callback_query(F.data == "x:stats")
async def extras_stats(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    st = await _collect_stats(session, db_user)
    kb = InlineKeyboardBuilder()
    kb.row(*_footer("x:home:3"))
    text = (
        "📊 <b>إحصائياتي الإيمانية</b>\n\n"
        f"📿 إجمالي التسبيحات: <b>{st['tasbih_total']}</b>\n"
        f"❤️ عناصر المفضلة: <b>{st['favorites']}</b>\n"
        f"📖 الختمات النشطة: <b>{st['khatmas']}</b> (صفحات: {st['khatma_pages']})\n"
        f"🌅 ورد اليوم: <b>{st['wird_done']}/{st['wird_target']}</b> صفحة · 🔥 سلسلة {st['wird_streak']} يوم\n"
        f"💰 نقاطي: <b>{st['points']}</b>\n"
        f"🕌 صلوات اليوم: <b>{st['prayers_today']}/5</b>\n"
        f"🌙 أيام الصيام المسجلة: <b>{st['fasting']}</b>\n"
        f"🔥 تحدي 40 يومًا: سلسلة {st['dhikr40_streak']} · إجمالي {st['dhikr40_total']}\n"
        f"🏆 المسابقة: أفضل نتيجة {st['quiz_best']}/5\n"
        f"🤲 أدعية محفوظة: {st['duas']} · 📝 تدبرات: {st['notes']} · 🎯 أهداف: {st['goals']} · ✅ مهام: {st['tasks']}"
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "x:badges")
async def extras_badges(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    st = await _collect_stats(session, db_user)
    badges = [
        ("🌱 البداية المباركة", "فتح البوت واستخدام قسم المزيد", True),
        ("📿 المثابر", "100 تسبيحة", st["tasbih_total"] >= 100),
        ("📖 قارئ الورد", "قراءة صفحة ورد اليوم", st["wird_done"] >= 1),
        ("🌙 الصوّام", "تسجيل يوم صيام", st["fasting"] >= 1),
        ("🔥 المواظب", "سلسلة 7 أيام في تحدي 40 يومًا", st["dhikr40_streak"] >= 7),
        ("🏆 حافظ المسابقة", "4 إجابات صحيحة أو أكثر في المسابقة", st["quiz_best"] >= 4),
        ("🕌 صاحب الخمس", "إتمام الصلوات الخمس في يوم", st["prayers_today"] >= 5),
        ("❤️ جامع الفوائد", "5 عناصر في المفضلة", st["favorites"] >= 5),
        ("📚 صاحب الختمة", "ختمة نشطة متقدمة (10 صفحات)", st["khatma_pages"] >= 10),
        ("📝 المدبّر", "تدبر واحد في دفترك", st["notes"] >= 1),
        ("🤲 الداعي", "دعاء واحد في دفترك", st["duas"] >= 1),
        ("🎯 صاحب الهدف", "هدف مسجل في أهدافك", st["goals"] >= 1),
    ]
    unlocked = sum(1 for b in badges if b[2])
    lines = [f"🏅 <b>إنجازاتي</b> — {unlocked}/{len(badges)}\n"]
    for title, desc, ok in badges:
        lines.append(f"{'✅' if ok else '🔒'} <b>{title}</b> — {desc}")
    kb = InlineKeyboardBuilder()
    kb.row(*_footer("x:home:3"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())
