"""قسم الحرم المكي الشريف — المحتوى يُضاف من لوحة المالك فقط."""
from __future__ import annotations

import html
import math
import os

from aiogram import F, Router
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InputMediaPhoto, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import HaramMedia
from bot.keyboards.common import nav_kb
from bot.services.haram_thumb_service import get_thumbnail_file, render_grid_async
from bot.services.stats_service import record_event

router = Router(name="haram")

PAGE_SIZE = 6

KINDS: dict[str, str] = {
    "video": "🎬 فيديوهات الحرم المكي",
    "live": "📡 البث المباشر",
    "clip": "🕋 مقاطع مختارة",
    "playlist": "📂 قوائم تشغيل",
}


async def _show_photo(
    callback: CallbackQuery,
    photo_path: str,
    caption: str,
    reply_markup,
) -> None:
    """يعرض صورة جديدة أو يستبدل الصورة الحالية، بدل رسالة نصية سابقة."""
    photo_msg = getattr(callback.message, "photo", None)
    if photo_msg:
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


@router.callback_query(F.data == "m:haram")
async def haram_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "haram")
    kb = InlineKeyboardBuilder()
    for kind, title in KINDS.items():
        count = (
            await session.execute(
                select(func.count(HaramMedia.id)).where(
                    HaramMedia.is_active.is_(True), HaramMedia.kind == kind
                )
            )
        ).scalar_one()
        kb.button(text=f"{title} ({count})", callback_data=f"hr:kind:{kind}:0")
    kb.adjust(1)
    kb.row(*nav_kb("menu:main"))
    total = (
        await session.execute(select(func.count(HaramMedia.id)).where(HaramMedia.is_active.is_(True)))
    ).scalar_one()
    if total == 0:
        body = (
            "🕋 <b>الحرم المكي الشريف</b>\n\n"
            "هذا القسم مستقل وجاهز لاستقبال المحتوى، ولم يُضف إليه محتوى بعد.\n"
            "سيتم إضافة الفيديوهات والبث المباشر ومقاطع الصلاة والتلاوات من الحرم "
            "عبر لوحة المالك قريبًا بإذن الله."
        )
    else:
        body = "🕋 <b>الحرم المكي الشريف</b>\n\nاختر القسم:"
    try:
        await callback.message.edit_text(body, reply_markup=kb.as_markup())
    except Exception:  # noqa: BLE001
        try:
            await callback.message.delete()
        except Exception:  # noqa: BLE001
            pass
        await callback.message.answer(body, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("hr:kind:"))
async def haram_kind(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    _, _, kind, page_s = callback.data.split(":")
    page = int(page_s)
    title = KINDS.get(kind, "المحتوى")
    total = (
        await session.execute(
            select(func.count(HaramMedia.id)).where(HaramMedia.is_active.is_(True), HaramMedia.kind == kind)
        )
    ).scalar_one()
    kb = InlineKeyboardBuilder()
    if total == 0:
        text = f"{title}\n\nلا يوجد محتوى في هذا القسم بعد. سيُضاف قريبًا بإذن الله."
    else:
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page = max(0, min(page, pages - 1))
        rows = (
            await session.execute(
                select(HaramMedia)
                .where(HaramMedia.is_active.is_(True), HaramMedia.kind == kind)
                .order_by(HaramMedia.sort_order, HaramMedia.id)
                .offset(page * PAGE_SIZE).limit(PAGE_SIZE)
            )
        ).scalars().all()
        grid_items = [
            {"title": item.title, "thumb": item.thumbnail_url}
            for item in rows
        ]
        if kind == "video" and any(item.get("thumb") for item in grid_items):
            grid_path = await render_grid_async(grid_items, page, pages)
            try:
                for i, item in enumerate(rows, 1):
                    kb.button(text=f"▶️ {i}", callback_data=f"hr:item:{item.id}")
                kb.adjust(3)
                nav = []
                if page > 0:
                    nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"hr:kind:{kind}:{page - 1}"))
                nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
                if page + 1 < pages:
                    nav.append(InlineKeyboardButton(text="➡️", callback_data=f"hr:kind:{kind}:{page + 1}"))
                kb.row(*nav)
                kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="m:haram"),
                       InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
                caption = (
                    f"{title}\n"
                    f"الصفحة {page + 1}/{pages} — اضغط على رقم المقطع لمشاهدته:"
                )
                await _show_photo(callback, grid_path, caption, kb.as_markup())
            finally:
                try:
                    os.remove(grid_path)
                except OSError:
                    pass
            return
        for item in rows:
            kb.button(text=f"▶️ {item.title}", callback_data=f"hr:item:{item.id}")
        kb.adjust(1)
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"hr:kind:{kind}:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
        if page + 1 < pages:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"hr:kind:{kind}:{page + 1}"))
        kb.row(*nav)
        text = f"{title}\nاختر ما تريد مشاهدته:"
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="m:haram"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("hr:item:"))
async def haram_item(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    item_id = int(callback.data.split(":")[2])
    item = await session.get(HaramMedia, item_id)
    if item is None or not item.is_active:
        await callback.answer("المحتوى غير متاح.", show_alert=True)
        return
    await record_event(session, db_user.id, "haram_view", str(item.id))
    text = f"🕋 <b>{html.escape(item.title)}</b>\n"
    if item.description:
        text += f"\n{html.escape(item.description[:500])}\n"
    kb = InlineKeyboardBuilder()
    kb.button(text="▶️ مشاهدة", url=item.url)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data=f"hr:kind:{item.kind}:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    thumb_path = None
    if item.thumbnail_url:
        thumb_path = await get_thumbnail_file(item.thumbnail_url)
    if thumb_path:
        try:
            await _show_photo(callback, thumb_path, text, kb.as_markup())
        finally:
            try:
                os.remove(thumb_path)
            except OSError:
                pass
    else:
        await callback.message.edit_text(text, reply_markup=kb.as_markup())
    await callback.answer()
