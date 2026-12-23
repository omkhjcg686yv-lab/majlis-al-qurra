"""قسم المفضلة الموحّد."""
from __future__ import annotations

import html
import math

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Favorite
from bot.keyboards.common import nav_kb
from bot.services.stats_service import record_event

router = Router(name="favorites")

PAGE_SIZE = 8

TYPE_LABELS: dict[str, str] = {
    "surah": "📖 سور",
    "reciter": "🎙️ قراء",
    "ayah": "📜 آيات",
    "mushaf_surah": "📚 سور المصحف",
    "dhikr": "🌙 أذكار",
    "hadith": "📜 أحاديث",
    "book": "📘 كتب",
}


def _open_callback(item_type: str, item_id: str) -> str | None:
    if item_type == "surah":
        return f"q:play:{item_id}"
    if item_type == "reciter":
        return f"q:reciter:{item_id}:0"
    if item_type == "ayah":
        return f"ms:ayah:{item_id}"
    if item_type == "mushaf_surah":
        return f"ms:surah:{item_id}:0"
    if item_type == "dhikr":
        return f"ad:dhikr:{item_id}:0"
    if item_type == "hadith":
        return f"h:item:{item_id}"
    if item_type == "book":
        return f"lb:book:{item_id}"
    return None


@router.callback_query(F.data == "m:favorites")
async def favorites_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "favorites")
    await _render(callback, session, db_user, 0)


@router.callback_query(F.data.startswith("fv:page:"))
async def favorites_page(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await _render(callback, session, db_user, int(callback.data.split(":")[2]))


async def _render(callback: CallbackQuery, session: AsyncSession, db_user, page: int) -> None:
    total = (
        await session.execute(select(func.count(Favorite.id)).where(Favorite.user_id == db_user.id))
    ).scalar_one()
    kb = InlineKeyboardBuilder()
    if total == 0:
        text = "❤️ <b>المفضلة</b>\n\nلم تضف شيئًا إلى المفضلة بعد. يمكنك إضافة السور والقراء والآيات والأذكار والأحاديث والكتب."
    else:
        counts = (
            await session.execute(
                select(Favorite.item_type, func.count(Favorite.id))
                .where(Favorite.user_id == db_user.id)
                .group_by(Favorite.item_type)
            )
        ).all()
        summary = " · ".join(f"{TYPE_LABELS.get(t, t)}: {c}" for t, c in counts)
        text = f"❤️ <b>المفضلة</b>\n{summary}\n"
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page = max(0, min(page, pages - 1))
        rows = (
            await session.execute(
                select(Favorite).where(Favorite.user_id == db_user.id)
                .order_by(Favorite.created_at.desc()).offset(page * PAGE_SIZE).limit(PAGE_SIZE)
            )
        ).scalars().all()
        for fav in rows:
            label = fav.title or TYPE_LABELS.get(fav.item_type, fav.item_type)
            open_cb = _open_callback(fav.item_type, fav.item_id)
            if open_cb:
                kb.button(text=f"{TYPE_LABELS.get(fav.item_type, '⭐')} {label}", callback_data=open_cb)
            else:
                kb.button(text=f"⭐ {label}", callback_data="noop")
            kb.button(text="🗑️", callback_data=f"fv:del:{fav.id}:{page}")
            kb.adjust(2)
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"fv:page:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
        if page + 1 < pages:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"fv:page:{page + 1}"))
        kb.row(*nav)
    kb.row(*nav_kb("menu:main"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("fv:del:"))
async def favorites_delete(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    _, _, fid_s, page_s = callback.data.split(":")
    fid, page = int(fid_s), int(page_s)
    fav = await session.get(Favorite, fid)
    if fav is None or fav.user_id != db_user.id:
        await callback.answer("العنصر غير موجود.", show_alert=True)
        return
    await session.execute(delete(Favorite).where(Favorite.id == fid, Favorite.user_id == db_user.id))
    await callback.answer("أُزيل من المفضلة.")
    await _render(callback, session, db_user, page)
