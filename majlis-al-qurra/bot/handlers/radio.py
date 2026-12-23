"""قسم «إذاعة القرآن الكريم»: قائمة محطات بث مباشر وتشغيلها في مشغّل المستخدم."""
from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.content.radio_stations import STATION_BY_KEY, STATIONS, RadioStation
from bot.keyboards.common import nav_kb
from bot.services.stats_service import record_event

logger = logging.getLogger(__name__)

router = Router(name="radio")

LIST_TEXT = (
    "📻 <b>إذاعة القرآن الكريم</b>\n"
    "<i>بثّ مباشر على مدار الساعة</i>\n\n"
    "اختر محطة من الأسفل، ثم اضغط «▶️ استمع الآن» ليُفتح البثّ في مشغّل الصوت "
    "على جهازك، ويستمر الاستماع أثناء استخدامك تليجرام."
)


def _list_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for station in STATIONS:
        kb.button(text=f"📻 {station.name}", callback_data=f"rd:st:{station.key}")
    kb.adjust(1)
    kb.row(*nav_kb("menu:main"))
    return kb.as_markup()


def _station_text(station: RadioStation) -> str:
    return (
        f"📻 <b>{html.escape(station.name)}</b>\n"
        f"<i>{html.escape(station.subtitle)}</i>\n\n"
        f"🌍 {html.escape(station.region)} — بثّ مباشر\n"
        "اضغط «▶️ استمع الآن» ليبدأ التشغيل في مشغّل الصوت على جهازك."
    )


def _station_kb(station: RadioStation) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="▶️ استمع الآن", url=station.url))
    kb.row(
        InlineKeyboardButton(text="🔙 قائمة المحطات", callback_data="m:radio"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    return kb.as_markup()


async def _show(callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup) -> None:
    """تعديل الرسالة الحالية، وإن تعذّر (رسالة قديمة أو صورة) نرسل رسالة جديدة."""
    try:
        await callback.message.edit_text(text, reply_markup=markup)
    except Exception:  # noqa: BLE001 - الرسالة قد تكون غير قابلة للتعديل
        await callback.message.answer(text, reply_markup=markup)


@router.callback_query(F.data == "m:radio")
async def radio_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "radio")
    await _show(callback, LIST_TEXT, _list_kb())


@router.callback_query(F.data.startswith("rd:st:"))
async def radio_station(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    key = (callback.data or "").split(":", 2)[-1]
    station = STATION_BY_KEY.get(key)
    if station is None:
        await callback.answer("هذه المحطة غير متاحة حاليًا.", show_alert=True)
        return
    await callback.answer()
    await record_event(session, db_user.id, "radio_play", station.key)
    await _show(callback, _station_text(station), _station_kb(station))
