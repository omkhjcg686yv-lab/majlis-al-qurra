"""قسم مواقيت الصلاة والتقويم الهجري واتجاه القبلة."""
from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.common import back_home, nav_kb
from bot.services import prayer_service
from bot.services.http import HttpError
from bot.services.stats_service import record_event

router = Router(name="prayer")


class PrayerStates(StatesGroup):
    city = State()


def _format_timings_text(data: dict, tz: str) -> str:
    lines = [f"🕌 <b>مواقيت الصلاة — {html.escape(data.get('city', ''))}</b>\n"]
    hijri = data.get("hijri") or {}
    if hijri.get("day"):
        lines.append(f"🗓️ {hijri.get('day')} {hijri.get('month_ar')} {hijri.get('year')} هـ — {html.escape(data.get('gregorian', ''))}\n")
    for key in ["Fajr", "Sunrise", "Dhuhr", "Asr", "Maghrib", "Isha"]:
        val = (data.get("timings") or {}).get(key)
        if val:
            lines.append(f"• {prayer_service.PRAYER_LABELS[key]}: <b>{val}</b>")
    nxt = prayer_service.next_prayer(data.get("timings") or {}, tz)
    if nxt:
        lines.append(f"\n⏳ الصلاة القادمة: <b>{nxt[0]}</b> بعد {nxt[2]}")
    return "\n".join(lines)


def _prayer_kb() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text="🔄 تحديث", callback_data="pr:refresh")
    kb.button(text="🏙️ تغيير المدينة", callback_data="pr:city")
    kb.button(text="🧭 طريقة الحساب", callback_data="pr:method")
    kb.button(text="🧭 اتجاه القبلة", callback_data="pr:qibla")
    kb.button(text="🔔 تنبيه الصلاة", callback_data="pr:notif")
    kb.adjust(2)
    kb.row(*nav_kb("menu:main"))
    return kb


@router.callback_query(F.data == "m:prayer")
async def prayer_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "prayer")
    try:
        data = await prayer_service.fetch_timings(
            db_user.city, db_user.country, db_user.calc_method, db_user.timezone
        )
    except HttpError as exc:
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(text="🏙️ تحديد المدينة", callback_data="pr:city"))
        kb.row(*nav_kb("menu:main"))
        await callback.message.edit_text(
            f"🕌 <b>مواقيت الصلاة</b>\n\n⚠️ {exc}\n\nالمدينة المحفوظة حاليًا: {html.escape(db_user.city)}",
            reply_markup=kb.as_markup(),
        )
        return
    data["city"] = db_user.city
    geo = await prayer_service.geocode_city(db_user.city, db_user.country)
    if geo:
        data["latitude"] = geo["latitude"]
        data["longitude"] = geo["longitude"]
    if data.get("timezone"):
        db_user.timezone = data["timezone"]
    if data.get("latitude") and data.get("longitude"):
        db_user.latitude = float(data["latitude"])
        db_user.longitude = float(data["longitude"])
    await callback.message.edit_text(_format_timings_text(data, db_user.timezone), reply_markup=_prayer_kb().as_markup())


@router.callback_query(F.data == "pr:refresh")
async def prayer_refresh(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await prayer_home(callback, session, db_user)


@router.callback_query(F.data == "pr:city")
async def prayer_city_start(callback: CallbackQuery, state: FSMContext, db_user) -> None:
    await callback.answer()
    await state.set_state(PrayerStates.city)
    await callback.message.edit_text(
        "🏙️ اكتب اسم المدينة ورمز الدولة بهذا الشكل:\n"
        "<code>الرياض، SA</code> أو <code>Cairo, EG</code> أو <code>Makkah, SA</code>\n\n"
        f"المدينة الحالية: {html.escape(db_user.city)}",
        reply_markup=back_home("m:prayer"),
    )


@router.message(PrayerStates.city, F.text)
async def prayer_city_do(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    raw = message.text.strip()
    if "," in raw:
        city, country = [p.strip() for p in raw.split(",", 1)]
    elif "،" in raw:
        city, country = [p.strip() for p in raw.split("،", 1)]
    else:
        city, country = raw, db_user.country or "SA"
    if not city:
        await message.answer("اكتب اسم المدينة.")
        return
    try:
        data = await prayer_service.fetch_timings(city, country, db_user.calc_method, db_user.timezone)
    except HttpError as exc:
        await message.answer(f"⚠️ {exc}\nتأكد من اسم المدينة ورمز الدولة، مثال: الرياض، SA")
        return
    await state.clear()
    db_user.city = city
    db_user.country = country.upper()
    geo = await prayer_service.geocode_city(city, country)
    if geo:
        data["latitude"] = geo["latitude"]
        data["longitude"] = geo["longitude"]
        if geo.get("timezone"):
            data["timezone"] = geo["timezone"]
    if data.get("timezone"):
        db_user.timezone = data["timezone"]
    if data.get("latitude") and data.get("longitude"):
        db_user.latitude = float(data["latitude"])
        db_user.longitude = float(data["longitude"])
    data["city"] = city
    kb = _prayer_kb()
    await message.answer(
        f"✅ تم ضبط المدينة: <b>{html.escape(city)}</b> (المنطقة الزمنية: {html.escape(db_user.timezone)})\n\n"
        + _format_timings_text(data, db_user.timezone),
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "pr:method")
async def prayer_method_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    kb = InlineKeyboardBuilder()
    for mid, title in prayer_service.CALC_METHODS.items():
        kb.button(text=title, callback_data=f"pr:method:{mid}")
    kb.adjust(1)
    kb.row(*nav_kb("m:prayer"))
    await callback.message.edit_text(
        "🧭 <b>طريقة حساب المواقيت</b>\nاختر الطريقة المعتمدة في بلدك:",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("pr:method:"))
async def prayer_method_set(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    mid = int(callback.data.split(":")[2])
    if mid not in prayer_service.CALC_METHODS:
        await callback.answer("طريقة غير معروفة.", show_alert=True)
        return
    db_user.calc_method = mid
    await callback.answer(f"✅ تم اختيار: {prayer_service.CALC_METHODS[mid]}")
    await prayer_home(callback, session, db_user)


@router.callback_query(F.data == "pr:qibla")
async def prayer_qibla(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.row(*nav_kb("m:prayer"))
    if not db_user.latitude or not db_user.longitude:
        await callback.message.edit_text(
            "🧭 <b>اتجاه القبلة</b>\n\nاضبط مدينتك أولًا من «مواقيت الصلاة» ثم أعد المحاولة.",
            reply_markup=kb.as_markup(),
        )
        return
    try:
        degrees = await prayer_service.fetch_qibla(db_user.latitude, db_user.longitude)
        dist = prayer_service.haversine_km(db_user.latitude, db_user.longitude, 21.4225, 39.8262)
        text = (
            "🧭 <b>اتجاه القبلة</b>\n\n"
            f"المدينة: {html.escape(db_user.city)}\n"
            f"الاتجاه: <b>{prayer_service.qibla_description(degrees)}</b>\n"
            f"المسافة إلى مكة المكرمة: نحو <b>{dist:,.0f} كم</b>\n\n"
            "وجّه أعلى هاتفك نحو الشمال، ثم أدره حتى يشير السهم إلى الاتجاه المذكور."
        )
    except HttpError as exc:
        text = f"⚠️ {exc}"
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "pr:notif")
async def prayer_notif(callback: CallbackQuery, db_user) -> None:
    db_user.notif_prayer = not db_user.notif_prayer
    await callback.answer("🔔 سيصلك تنبيه الصلاة" if db_user.notif_prayer else "🔕 أُوقف تنبيه الصلاة")
