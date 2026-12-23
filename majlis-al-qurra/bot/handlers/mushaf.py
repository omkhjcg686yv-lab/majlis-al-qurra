"""قسم المصحف الشريف — السور، الصفحات، البحث، التفسير، العلامات، الختمة."""
from __future__ import annotations

import html
import math
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.surahs import JUZ_STARTS, SURAH_BY_NUMBER, SURAHS, TOTAL_PAGES, juz_of
from bot.database.models import Bookmark, Favorite, Khatma, Reciter
from bot.keyboards.common import back_home, main_menu, nav_kb
from bot.services import quran_service
from bot.services.http import HttpError
from bot.services.stats_service import record_event

router = Router(name="mushaf")

SURAH_PAGE_SIZE = 12
VERSES_PER_PAGE = 8
MAX_TEXT = 3600


class MushafStates(StatesGroup):
    goto_page = State()
    search = State()
    tafsir = State()
    listen = State()
    khatma_target = State()


async def _default_reciter(session: AsyncSession, db_user) -> Reciter | None:
    prefs = db_user.settings_json or {}
    rid = prefs.get("last_reciter_id")
    if rid:
        r = await session.get(Reciter, rid)
        if r and r.is_active:
            return r
    return (
        await session.execute(
            select(Reciter).where(Reciter.is_active.is_(True)).order_by(Reciter.sort_order).limit(1)
        )
    ).scalar_one_or_none()


def _cut(text: str, limit: int = MAX_TEXT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rsplit("\n", 1)[0] + "\n…"


@router.callback_query(F.data == "m:mushaf")
async def mushaf_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "mushaf")
    kb = InlineKeyboardBuilder()
    kb.button(text="⏯️ متابعة القراءة", callback_data="ms:continue")
    kb.button(text="📖 السور (114)", callback_data="ms:surahs:0")
    kb.button(text="📄 صفحة المصحف", callback_data="ms:goto")
    kb.button(text="🔎 البحث في القرآن", callback_data="ms:search")
    kb.button(text="📘 تفسير آية", callback_data="ms:tafsir")
    kb.button(text="🎧 الاستماع لسورة", callback_data="ms:listen")
    kb.button(text="🏵️ العلامات المرجعية", callback_data="ms:bookmarks:0")
    kb.button(text="📿 الختمة", callback_data="ms:khatma")
    kb.adjust(2)
    kb.row(*nav_kb("menu:main"))
    text = (
        "📚 <b>المصحف الشريف</b>\n\n"
        f"آخر صفحة وصلت إليها: <b>{db_user.last_page}</b> من {TOTAL_PAGES}\n"
        "المصدر: نص المصحف برواية حفص عن عاصم (الرسم العثماني) — مصحف المدينة.\n\n"
        "اختر ما تريد:"
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "ms:continue")
async def mushaf_continue(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    page = max(1, min(db_user.last_page or 1, TOTAL_PAGES))
    kb = InlineKeyboardBuilder()
    kb.button(text=f"📄 فتح الصفحة {page}", callback_data=f"ms:page:{page}")
    kb.row(*nav_kb("m:mushaf"))
    await callback.message.edit_text(
        f"⏯️ <b>متابعة القراءة</b>\n\nآخر صفحة: الصفحة {page} من {TOTAL_PAGES}.\nاضغط للفتح.",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("ms:surahs:"))
async def mushaf_surah_list(callback: CallbackQuery) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    total_pages = math.ceil(len(SURAHS) / SURAH_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = SURAHS[page * SURAH_PAGE_SIZE:(page + 1) * SURAH_PAGE_SIZE]
    kb = InlineKeyboardBuilder()
    for s in chunk:
        kb.button(text=f"{s.number}. {s.name} ({s.revelation})", callback_data=f"ms:surah:{s.number}:0")
    kb.adjust(2)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"ms:surahs:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"ms:surahs:{page + 1}"))
    kb.row(*nav)
    kb.row(*nav_kb("m:mushaf"))
    await callback.message.edit_text(
        "📖 <b>سور القرآن الكريم</b>\nاختر سورة للقراءة:",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("ms:surah:"))
async def mushaf_surah_view(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    _, _, surah_s, vpage_s = callback.data.split(":")
    surah_no, vpage = int(surah_s), int(vpage_s)
    info = SURAH_BY_NUMBER.get(surah_no)
    if info is None:
        await callback.answer("السورة غير موجودة.", show_alert=True)
        return
    try:
        verses = await quran_service.get_surah_verses(surah_no)
    except HttpError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    total_pages = max(1, math.ceil(len(verses) / VERSES_PER_PAGE))
    vpage = max(0, min(vpage, total_pages - 1))
    chunk = verses[vpage * VERSES_PER_PAGE:(vpage + 1) * VERSES_PER_PAGE]
    body = "\n\n".join(
        f"<b>({v['number']})</b> {html.escape(v['text'])}" for v in chunk
    )
    header = (
        f"📖 <b>سورة {info.name}</b> — {info.revelation} — {info.ayahs} آية\n"
        f"الجزء {juz_of(surah_no, chunk[0]['number'] if chunk else 1)}\n\n"
    )
    kb = InlineKeyboardBuilder()
    nav = []
    if vpage > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"ms:surah:{surah_no}:{vpage - 1}"))
    nav.append(InlineKeyboardButton(text=f"{vpage + 1}/{total_pages}", callback_data="noop"))
    if vpage + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"ms:surah:{surah_no}:{vpage + 1}"))
    kb.row(*nav)
    kb.row(
        InlineKeyboardButton(text="🎧 استماع للسورة", callback_data=f"ms:listen:{surah_no}"),
        InlineKeyboardButton(text="❤️ المفضلة", callback_data=f"ms:favsurah:{surah_no}"),
    )
    kb.row(
        InlineKeyboardButton(text="📘 تفسير", callback_data=f"ms:tafsir_prompt:{surah_no}"),
        InlineKeyboardButton(text="🔙 السور", callback_data="ms:surahs:0"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    await callback.message.edit_text(_cut(header + body), reply_markup=kb.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith("ms:favsurah:"))
async def mushaf_fav_surah(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    surah_no = int(callback.data.split(":")[2])
    info = SURAH_BY_NUMBER.get(surah_no)
    if not info:
        await callback.answer("غير متاح.", show_alert=True)
        return
    fav = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id, Favorite.item_type == "mushaf_surah",
                Favorite.item_id == str(surah_no),
            )
        )
    ).scalar_one_or_none()
    if fav:
        await session.delete(fav)
        await callback.answer("أُزيلت من المفضلة.")
    else:
        session.add(Favorite(
            user_id=db_user.id, item_type="mushaf_surah", item_id=str(surah_no),
            title=f"سورة {info.name}", meta={"surah": surah_no},
        ))
        await callback.answer("أُضيفت إلى المفضلة ❤️")


@router.callback_query(F.data == "ms:goto")
async def mushaf_goto_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(MushafStates.goto_page)
    await callback.message.edit_text(
        f"📄 اكتب رقم الصفحة من 1 إلى {TOTAL_PAGES}:",
        reply_markup=back_home("m:mushaf"),
    )


@router.message(MushafStates.goto_page, F.text)
async def mushaf_goto_do(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    text = message.text.strip()
    if not text.isdigit() or not (1 <= int(text) <= TOTAL_PAGES):
        await message.answer(f"اكتب رقمًا صحيحًا بين 1 و{TOTAL_PAGES}.")
        return
    await state.clear()
    page = int(text)
    try:
        verses = await quran_service.get_page_verses(page)
    except HttpError as exc:
        await message.answer(str(exc), reply_markup=back_home("m:mushaf"))
        return
    await _show_page(message, session, db_user, page, verses, edit=False)


@router.callback_query(F.data.startswith("ms:page:"))
async def mushaf_page(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    page = int(callback.data.split(":")[2])
    if not (1 <= page <= TOTAL_PAGES):
        await callback.answer("رقم صفحة غير صحيح.", show_alert=True)
        return
    try:
        verses = await quran_service.get_page_verses(page)
    except HttpError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await _show_page(callback.message, session, db_user, page, verses, edit=True)
    await callback.answer()
    await record_event(session, db_user.id, "mushaf_page", str(page))


async def _show_page(message, session: AsyncSession, db_user, page: int, verses: list[dict], edit: bool) -> None:
    db_user.last_page = page
    await record_event(session, db_user.id, "mushaf_read", str(page))
    # تحديث الختمة النشطة تلقائيًا
    khatma = (
        await session.execute(
            select(Khatma).where(Khatma.user_id == db_user.id, Khatma.is_active.is_(True)).order_by(Khatma.id.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if khatma and page > khatma.current_page:
        khatma.current_page = min(page, khatma.total_pages)
        if khatma.current_page >= khatma.total_pages and khatma.completed_at is None:
            khatma.completed_at = datetime.now(timezone.utc)
    first_key = verses[0]["key"] if verses else ""
    if first_key:
        s_no, a_no = map(int, first_key.split(":"))
        juz = juz_of(s_no, a_no)
        first_surah = SURAH_BY_NUMBER.get(s_no)
    else:
        juz, first_surah = 1, None
    lines = []
    current_surah = None
    for v in verses:
        if v["surah"] != current_surah:
            current_surah = v["surah"]
            lines.append(f"\n── سورة {v['surah_name']} ──")
        lines.append(f"({v['ayah']}) {v['text']}")
    body = "\n".join(lines).strip()
    header = f"📄 <b>الصفحة {page}</b> من {TOTAL_PAGES} — الجزء {juz}\n"
    if first_surah:
        header += f"تبدأ بسورة {first_surah.name}\n"
    header += "\n"
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="⬅️ السابقة", callback_data=f"ms:page:{page - 1}" if page > 1 else "noop"),
        InlineKeyboardButton(text="➡️ التالية", callback_data=f"ms:page:{page + 1}" if page < TOTAL_PAGES else "noop"),
    )
    kb.row(
        InlineKeyboardButton(text="🔖 حفظ علامة", callback_data=f"ms:bm_page:{page}"),
        InlineKeyboardButton(text="🔎 بحث", callback_data="ms:search"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    text = _cut(header + html.escape(body))
    if edit:
        try:
            await message.edit_text(text, reply_markup=kb.as_markup())
        except Exception:  # noqa: BLE001
            await message.answer(text, reply_markup=kb.as_markup())
    else:
        await message.answer(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("ms:bm_page:"))
async def mushaf_bookmark_page(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    page = int(callback.data.split(":")[2])
    session.add(Bookmark(user_id=db_user.id, surah=0, ayah=0, page=page, note=f"صفحة {page}"))
    await callback.answer(f"🔖 حُفظت الصفحة {page} في العلامات.")


@router.callback_query(F.data == "ms:search")
async def mushaf_search_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(MushafStates.search)
    await callback.message.edit_text("🔎 اكتب كلمة أو عبارة للبحث في نصوص القرآن:", reply_markup=back_home("m:mushaf"))


@router.message(MushafStates.search, F.text)
async def mushaf_search_do(message: Message, session: AsyncSession, state: FSMContext, db_user) -> None:
    query = message.text.strip()
    await state.clear()
    if len(query) < 2:
        await message.answer("اكتب كلمة من حرفين على الأقل.", reply_markup=back_home("m:mushaf"))
        return
    try:
        results = await quran_service.search_quran(query)
    except HttpError as exc:
        await message.answer(str(exc), reply_markup=back_home("m:mushaf"))
        return
    if not results:
        await message.answer("لم أجد آيات مطابقة. جرّب كلمة أخرى.", reply_markup=back_home("m:mushaf"))
        return
    await record_event(session, db_user.id, "quran_search", query[:80])
    kb = InlineKeyboardBuilder()
    lines = [f"🔎 <b>نتائج البحث عن «{html.escape(query)}»</b>\n"]
    for i, r in enumerate(results[:8], 1):
        s_no = int(r["key"].split(":")[0]) if ":" in r["key"] else 0
        s_name = SURAH_BY_NUMBER.get(s_no).name if SURAH_BY_NUMBER.get(s_no) else ""
        clean = html.escape(r["highlighted"].replace("<em>", "").replace("</em>", "") or r["text"])
        lines.append(f"<b>{i}.</b> {s_name} ({r['key']})\n{clean}")
        kb.button(text=f"{i}. {s_name} ({r['key']})", callback_data=f"ms:ayah:{r['key']}")
    kb.adjust(2)
    kb.row(*nav_kb("m:mushaf"))
    await message.answer(_cut("\n\n".join(lines)), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("ms:ayah:"))
async def mushaf_ayah_view(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    key = callback.data.split(":")[2] + ":" + callback.data.split(":")[3]
    try:
        s_no, a_no = map(int, key.split(":"))
        verse = await quran_service.get_ayah(s_no, a_no)
    except Exception:  # noqa: BLE001
        verse = None
    if not verse:
        await callback.answer("تعذّر جلب الآية.", show_alert=True)
        return
    s_name = SURAH_BY_NUMBER.get(s_no).name if SURAH_BY_NUMBER.get(s_no) else ""
    kb = InlineKeyboardBuilder()
    kb.button(text="📘 التفسير", callback_data=f"ms:tafsir:{s_no}:{a_no}")
    kb.button(text="🔖 حفظ علامة", callback_data=f"ms:bm:{s_no}:{a_no}")
    kb.button(text="❤️ المفضلة", callback_data=f"ms:favayah:{s_no}:{a_no}")
    kb.adjust(2)
    kb.row(*nav_kb("m:mushaf"))
    text = (
        f"📖 <b>سورة {s_name} — الآية {a_no}</b>\n\n"
        f"{html.escape(verse['text'])}\n\n"
        f"الجزء {juz_of(s_no, a_no)}"
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith("ms:tafsir:"))
async def mushaf_tafsir(callback: CallbackQuery) -> None:
    _, _, s_s, a_s = callback.data.split(":")
    s_no, a_no = int(s_s), int(a_s)
    tafsir = await quran_service.get_tafsir(s_no, a_no)
    await callback.answer()
    s_name = SURAH_BY_NUMBER.get(s_no).name if SURAH_BY_NUMBER.get(s_no) else ""
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data=f"ms:ayah:{s_no}:{a_no}"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    if not tafsir:
        text = "التفسير غير متاح لهذه الآية حاليًا من المصدر."
    else:
        text = (
            f"📘 <b>تفسير الآية {a_no} من سورة {s_name}</b>\n"
            f"<i>المصدر: التفسير الميسر</i>\n\n{html.escape(tafsir)}"
        )
    await callback.message.edit_text(_cut(text), reply_markup=kb.as_markup())


@router.callback_query(F.data == "ms:tafsir")
async def mushaf_tafsir_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(MushafStates.tafsir)
    await callback.message.edit_text(
        "📘 اكتب رقم السورة ورقم الآية بهذا الشكل: <code>18:10</code>",
        reply_markup=back_home("m:mushaf"),
    )


@router.callback_query(F.data.startswith("ms:tafsir_prompt:"))
async def mushaf_tafsir_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    surah_no = callback.data.split(":")[2]
    await state.set_state(MushafStates.tafsir)
    await state.update_data(tafsir_surah=surah_no)
    await callback.message.answer(f"📘 اكتب رقم الآية من سورة {SURAH_BY_NUMBER[int(surah_no)].name}:")


@router.message(MushafStates.tafsir, F.text)
async def mushaf_tafsir_do(message: Message, state: FSMContext, session: AsyncSession) -> None:
    data = await state.get_data()
    text = message.text.strip().replace("،", ":").replace(" ", ":")
    s_no = None
    a_no = None
    if ":" in text:
        parts = text.split(":")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            s_no, a_no = int(parts[0]), int(parts[1])
    elif data.get("tafsir_surah") and text.isdigit():
        s_no, a_no = int(data["tafsir_surah"]), int(text)
    if not s_no or not a_no or s_no not in SURAH_BY_NUMBER or not (1 <= a_no <= SURAH_BY_NUMBER[s_no].ayahs):
        await message.answer("صيغة غير صحيحة. اكتب مثلًا: 18:10", reply_markup=back_home("m:mushaf"))
        return
    await state.clear()
    tafsir = await quran_service.get_tafsir(s_no, a_no)
    name = SURAH_BY_NUMBER[s_no].name
    kb = InlineKeyboardBuilder()
    kb.row(*nav_kb("m:mushaf"))
    if not tafsir:
        await message.answer("التفسير غير متاح لهذه الآية حاليًا من المصدر.", reply_markup=kb.as_markup())
        return
    await message.answer(
        _cut(f"📘 <b>تفسير الآية {a_no} من سورة {name}</b>\n<i>المصدر: التفسير الميسر</i>\n\n{html.escape(tafsir)}"),
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("ms:bm:"))
async def mushaf_bookmark_ayah(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    _, _, s_s, a_s = callback.data.split(":")
    s_no, a_no = int(s_s), int(a_s)
    session.add(Bookmark(user_id=db_user.id, surah=s_no, ayah=a_no, page=db_user.last_page))
    await callback.answer(f"🔖 حُفظت الآية {a_no} من سورة {SURAH_BY_NUMBER[s_no].name}.")


@router.callback_query(F.data.startswith("ms:favayah:"))
async def mushaf_fav_ayah(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    _, _, s_s, a_s = callback.data.split(":")
    s_no, a_no = int(s_s), int(a_s)
    item_id = f"{s_no}:{a_no}"
    fav = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id, Favorite.item_type == "ayah", Favorite.item_id == item_id
            )
        )
    ).scalar_one_or_none()
    if fav:
        await session.delete(fav)
        await callback.answer("أُزيلت من المفضلة.")
        return
    try:
        verse = await quran_service.get_ayah(s_no, a_no)
    except Exception:  # noqa: BLE001
        verse = None
    text = verse["text"] if verse else ""
    session.add(Favorite(
        user_id=db_user.id, item_type="ayah", item_id=item_id,
        title=f"سورة {SURAH_BY_NUMBER[s_no].name} — آية {a_no}",
        meta={"surah": s_no, "ayah": a_no, "text": text},
    ))
    await callback.answer("أُضيفت إلى المفضلة ❤️")


@router.callback_query(F.data.startswith("ms:bookmarks:"))
async def mushaf_bookmarks(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await _render_bookmarks(callback.message, session, db_user, int(callback.data.split(":")[2]))


async def _render_bookmarks(message, session: AsyncSession, db_user, page: int) -> None:
    per = 6
    total = (
        await session.execute(select(func.count(Bookmark.id)).where(Bookmark.user_id == db_user.id))
    ).scalar_one()
    pages = max(1, math.ceil(total / per))
    page = max(0, min(page, pages - 1))
    rows = (
        await session.execute(
            select(Bookmark).where(Bookmark.user_id == db_user.id)
            .order_by(Bookmark.id.desc()).offset(page * per).limit(per)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    if not rows:
        text = "🏵️ <b>العلامات المرجعية</b>\n\nلا توجد علامات محفوظة بعد."
    else:
        text = "🏵️ <b>العلامات المرجعية</b>\nاختر علامة لفتحها:"
        for b in rows:
            if b.surah and SURAH_BY_NUMBER.get(b.surah):
                label = f"📖 {SURAH_BY_NUMBER[b.surah].name} — آية {b.ayah}"
                kb.button(text=label, callback_data=f"ms:ayah:{b.surah}:{b.ayah}")
            else:
                kb.button(text=f"📄 صفحة {b.page}", callback_data=f"ms:page:{b.page}")
            kb.button(text="🗑️", callback_data=f"ms:bm_del:{b.id}:{page}")
    kb.adjust(2)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"ms:bookmarks:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"ms:bookmarks:{page + 1}"))
    kb.row(*nav)
    kb.row(*nav_kb("m:mushaf"))
    await message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("ms:bm_del:"))
async def mushaf_bookmark_delete(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    _, _, bid, page = callback.data.split(":")
    bm = await session.get(Bookmark, int(bid))
    if bm and bm.user_id == db_user.id:
        await session.delete(bm)
        await callback.answer("🗑️ حُذفت العلامة.")
    else:
        await callback.answer("العلامة غير موجودة.", show_alert=True)
        return
    await _render_bookmarks(callback.message, session, db_user, int(page))


@router.callback_query(F.data == "ms:listen")
async def mushaf_listen_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(MushafStates.listen)
    await callback.message.edit_text("🎧 اكتب اسم السورة أو رقمها للاستماع إليها:", reply_markup=back_home("m:mushaf"))


@router.message(MushafStates.listen, F.text)
async def mushaf_listen_do(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    await state.clear()
    results = quran_service.search_surahs(message.text.strip())
    if not results:
        await message.answer("لم أجد السورة.", reply_markup=back_home("m:mushaf"))
        return
    reciter = await _default_reciter(session, db_user)
    if reciter is None:
        await message.answer("لا يوجد قارئ متاح حاليًا.", reply_markup=back_home("m:mushaf"))
        return
    await _play_surah(message, session, db_user, reciter, results[0].number)


@router.callback_query(F.data.startswith("ms:listen:"))
async def mushaf_listen_cb(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    surah_no = int(callback.data.split(":")[2])
    reciter = await _default_reciter(session, db_user)
    if reciter is None:
        await callback.answer("لا يوجد قارئ متاح حاليًا.", show_alert=True)
        return
    await callback.answer()
    await _play_surah(callback.message, session, db_user, reciter, surah_no)


async def _play_surah(message, session: AsyncSession, db_user, reciter: Reciter, surah_no: int) -> None:
    info = SURAH_BY_NUMBER.get(surah_no)
    if info is None:
        await message.answer("السورة غير موجودة.")
        return
    try:
        url = await quran_service.resolve_surah_audio(reciter, surah_no)
    except HttpError as exc:
        await message.answer(str(exc), reply_markup=back_home("m:mushaf"))
        return
    await record_event(session, db_user.id, "listen", reciter.name_ar)
    kb = InlineKeyboardBuilder()
    if surah_no < 114:
        kb.button(text="⏭️ التالية", callback_data=f"ms:listen:{surah_no + 1}")
    kb.button(text="📖 قراءة السورة", callback_data=f"ms:surah:{surah_no}:0")
    kb.row(*nav_kb("m:mushaf"))
    await message.answer_audio(
        audio=url,
        title=f"سورة {info.name}",
        performer=reciter.name_ar,
        caption=f"📖 <b>سورة {info.name}</b>\n🎙️ {html.escape(reciter.name_ar)}",
        reply_markup=kb.as_markup(),
    )


# ── الختمة ──
@router.callback_query(F.data == "ms:khatma")
async def khatma_menu(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    khatma = (
        await session.execute(
            select(Khatma).where(Khatma.user_id == db_user.id, Khatma.is_active.is_(True)).order_by(Khatma.id.desc()).limit(1)
        )
    ).scalar_one_or_none()
    kb = InlineKeyboardBuilder()
    if khatma is None:
        text = "📿 <b>الختمة</b>\n\nلا توجد ختمة نشطة حاليًا. ابدأ ختمة جديدة وتابع تقدمك يوميًا."
        kb.button(text="✨ بدء ختمة جديدة", callback_data="ms:khatma:start")
    else:
        progress = int(khatma.current_page / khatma.total_pages * 100)
        complete = khatma.completed_at is not None or khatma.current_page >= khatma.total_pages
        text = (
            "📿 <b>الختمة الحالية</b>\n\n"
            f"التقدم: الصفحة <b>{khatma.current_page}</b> من {khatma.total_pages} ({progress}%)\n"
            f"الهدف اليومي: {khatma.daily_target} صفحة\n"
            + ("✅ أتممت الختمة، تقبّل الله منك!" if complete else "واصل القراءة — أنت في الطريق.")
        )
        kb.button(text="▶️ تسجيل قراءة صفحة (+1)", callback_data="ms:khatma:inc")
        kb.button(text="✏️ تغيير الهدف اليومي", callback_data="ms:khatma:target")
        kb.button(text="🔄 ختمة جديدة", callback_data="ms:khatma:start")
        kb.button(text="⏹️ إنهاء الختمة", callback_data="ms:khatma:stop")
    kb.adjust(1)
    kb.row(*nav_kb("m:mushaf"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())
    await callback.answer()


@router.callback_query(F.data == "ms:khatma:start")
async def khatma_start(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    old = (
        await session.execute(
            select(Khatma).where(Khatma.user_id == db_user.id, Khatma.is_active.is_(True))
        )
    ).scalars().all()
    for k in old:
        k.is_active = False
    session.add(Khatma(user_id=db_user.id, total_pages=TOTAL_PAGES, current_page=0, daily_target=4))
    await callback.answer("✨ بدأت ختمة جديدة. بالتوفيق!")
    await khatma_menu(callback, session, db_user)


@router.callback_query(F.data == "ms:khatma:inc")
async def khatma_inc(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    khatma = (
        await session.execute(
            select(Khatma).where(Khatma.user_id == db_user.id, Khatma.is_active.is_(True)).order_by(Khatma.id.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if khatma is None:
        await callback.answer("لا توجد ختمة نشطة. ابدأ ختمة جديدة.", show_alert=True)
        return
    khatma.current_page = min(khatma.total_pages, khatma.current_page + 1)
    db_user.last_page = max(1, khatma.current_page)
    if khatma.current_page >= khatma.total_pages and khatma.completed_at is None:
        khatma.completed_at = datetime.now(timezone.utc)
        await record_event(session, db_user.id, "khatma_complete")
    await callback.answer(f"سُجّلت الصفحة {khatma.current_page} ✅")
    await khatma_menu(callback, session, db_user)


@router.callback_query(F.data == "ms:khatma:target")
async def khatma_target_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(MushafStates.khatma_target)
    await callback.message.edit_text("✏️ اكتب عدد الصفحات اليومية المستهدفة (1 - 604):", reply_markup=back_home("m:mushaf"))


@router.message(MushafStates.khatma_target, F.text)
async def khatma_target_do(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    text = message.text.strip()
    if not text.isdigit() or not (1 <= int(text) <= 604):
        await message.answer("اكتب رقمًا بين 1 و604.")
        return
    await state.clear()
    khatma = (
        await session.execute(
            select(Khatma).where(Khatma.user_id == db_user.id, Khatma.is_active.is_(True)).order_by(Khatma.id.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if khatma is None:
        await message.answer("لا توجد ختمة نشطة.", reply_markup=back_home("m:mushaf"))
        return
    khatma.daily_target = int(text)
    await message.answer(f"✅ تم تحديث الهدف اليومي إلى {text} صفحة.", reply_markup=back_home("m:mushaf"))


@router.callback_query(F.data == "ms:khatma:stop")
async def khatma_stop(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    old = (
        await session.execute(
            select(Khatma).where(Khatma.user_id == db_user.id, Khatma.is_active.is_(True))
        )
    ).scalars().all()
    for k in old:
        k.is_active = False
    await callback.answer("أُنهيت الختمة النشطة.")
    await khatma_menu(callback, session, db_user)
