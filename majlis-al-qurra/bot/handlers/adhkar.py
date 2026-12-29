"""قسم الأذكار والورد اليومي والإشعارات."""
from __future__ import annotations

import html
import math
from datetime import date, datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import DailyWird, Dhikr, DhikrCategory, Favorite
from bot.keyboards.common import back_home, nav_kb
from bot.services import wird_service
from bot.services.stats_service import record_event

router = Router(name="adhkar")

CAT_PAGE_SIZE = 8
DHIKR_PAGE_SIZE = 5


class AdhkarStates(StatesGroup):
    wird_target = State()
    wird_time = State()


def _today() -> date:
    return datetime.now(timezone.utc).date()


@router.callback_query(F.data == "m:adhkar")
async def adhkar_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "adhkar")
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="📿 الأذكار", callback_data="ad:cats:0"))
    kb.row(InlineKeyboardButton(text="🌅 ورد اليوم", callback_data="ad:wird"))
    kb.row(InlineKeyboardButton(text="🔔 إعدادات الإشعارات", callback_data="ad:notif"))
    kb.row(*nav_kb("menu:main"))
    count = (
        await session.execute(select(func.count(Dhikr.id)).join(DhikrCategory).where(Dhikr.is_active.is_(True)))
    ).scalar_one()
    text = (
        "🌙 <b>الأذكار والورد اليومي</b>\n\n"
        "أذكار الصباح والمساء والنوم والصلاة والأدعية والرقية الشرعية وغيرها، "
        "مع عدّاد لكل ذكر وتذكيرات يومية اختيارية.\n\n"
        f"عدد الأذكار المتاحة: <b>{count}</b>"
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("ad:cats:"))
async def adhkar_categories(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    total = (
        await session.execute(select(func.count(DhikrCategory.id)).where(DhikrCategory.is_active.is_(True)))
    ).scalar_one()
    pages = max(1, math.ceil(total / CAT_PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    rows = (
        await session.execute(
            select(DhikrCategory).where(DhikrCategory.is_active.is_(True))
            .order_by(DhikrCategory.sort_order).offset(page * CAT_PAGE_SIZE).limit(CAT_PAGE_SIZE)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    for c in rows:
        kb.button(text=f"{c.icon} {c.title}", callback_data=f"ad:cat:{c.key}:0")
    kb.adjust(2)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"ad:cats:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"ad:cats:{page + 1}"))
    kb.row(*nav)
    kb.row(*nav_kb("m:adhkar"))
    await callback.message.edit_text(
        "📿 <b>أقسام الأذكار</b>\nاختر القسم:", reply_markup=kb.as_markup()
    )


@router.callback_query(F.data.startswith("ad:cat:"))
async def adhkar_category_list(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    _, _, key, page_s = callback.data.split(":")
    page = int(page_s)
    cat = (
        await session.execute(select(DhikrCategory).where(DhikrCategory.key == key))
    ).scalar_one_or_none()
    if cat is None:
        await callback.answer("القسم غير موجود.", show_alert=True)
        return
    total = (
        await session.execute(select(func.count(Dhikr.id)).where(Dhikr.category_id == cat.id, Dhikr.is_active.is_(True)))
    ).scalar_one()
    pages = max(1, math.ceil(total / DHIKR_PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    rows = (
        await session.execute(
            select(Dhikr).where(Dhikr.category_id == cat.id, Dhikr.is_active.is_(True))
            .order_by(Dhikr.sort_order, Dhikr.id).offset(page * DHIKR_PAGE_SIZE).limit(DHIKR_PAGE_SIZE)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    for d in rows:
        preview = d.text[:45].replace("\n", " ") + ("…" if len(d.text) > 45 else "")
        kb.button(text=f"📿 {preview}", callback_data=f"ad:dhikr:{d.id}:0")
    kb.adjust(1)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"ad:cat:{key}:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"ad:cat:{key}:{page + 1}"))
    kb.row(*nav)
    kb.row(InlineKeyboardButton(text="🔙 الأقسام", callback_data="ad:cats:0"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    text = f"{cat.icon} <b>{html.escape(cat.title)}</b>"
    if cat.description:
        text += f"\n{html.escape(cat.description)}"
    text += "\n\nاختر ذكرًا:"
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("ad:dhikr:"))
async def adhkar_dhikr_view(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    _, _, did_s, _ = callback.data.split(":")
    did = int(did_s)
    dhikr = await session.get(Dhikr, did)
    if dhikr is None or not dhikr.is_active:
        await callback.answer("الذكر غير متاح.", show_alert=True)
        return
    cat = await session.get(DhikrCategory, dhikr.category_id)
    fav = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id, Favorite.item_type == "dhikr", Favorite.item_id == str(did)
            )
        )
    ).scalar_one_or_none()
    prefs = db_user.settings_json or {}
    counts = prefs.get("adhkar_counts") or {}
    today_str = _today().isoformat()
    if counts.get("date") != today_str:
        counts = {"date": today_str, "counts": {}}
    current = counts.get("counts", {}).get(str(did), 0)

    text = f"📿 <b>{html.escape(cat.title) if cat else 'ذكر'}</b>\n\n"
    text += f"{html.escape(dhikr.text)}\n\n"
    text += f"🔁 عدد المرات: <b>{dhikr.repeat_count}</b>\n"
    if dhikr.source:
        text += f"📚 المصدر: {html.escape(dhikr.source)}\n"
    if dhikr.explanation:
        text += f"\n💡 {html.escape(dhikr.explanation)}"
    if current:
        text += f"\n\n🔢 عدّادك اليوم: <b>{current}</b>"

    kb = InlineKeyboardBuilder()
    kb.button(text=f"📿 عدّاد ({current}/{dhikr.repeat_count})", callback_data=f"ad:inc:{did}:{callback.data.split(':')[3]}")
    kb.button(text="💔 إزالة من المفضلة" if fav else "❤️ المفضلة", callback_data=f"ad:fav:{did}")
    kb.button(text="📤 مشاركة", callback_data=f"ad:share:{did}")
    kb.adjust(1)
    back = f"ad:cat:{cat.key}:0" if cat else "ad:cats:0"
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data=back),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())
    await callback.answer()


@router.callback_query(F.data.startswith("ad:inc:"))
async def adhkar_inc(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    parts = callback.data.split(":")
    did = int(parts[2])
    dhikr = await session.get(Dhikr, did)
    if dhikr is None:
        await callback.answer("الذكر غير متاح.", show_alert=True)
        return
    prefs = dict(db_user.settings_json or {})
    counts = dict(prefs.get("adhkar_counts") or {})
    today_str = _today().isoformat()
    if counts.get("date") != today_str:
        counts = {"date": today_str, "counts": {}}
    inner = dict(counts.get("counts") or {})
    current = int(inner.get(str(did), 0)) + 1
    if current >= dhikr.repeat_count:
        current = 0
        toast = f"✅ أتممت الذكر ({dhikr.repeat_count}) — تقبّل الله!"
    else:
        toast = f"📿 {current}/{dhikr.repeat_count}"
    inner[str(did)] = current
    counts["counts"] = inner
    prefs["adhkar_counts"] = counts
    db_user.settings_json = prefs
    await record_event(session, db_user.id, "dhikr")
    await callback.answer(toast)
    try:
        await adhkar_dhikr_view(callback, session, db_user)
    except Exception:  # noqa: BLE001
        pass


@router.callback_query(F.data.startswith("ad:fav:"))
async def adhkar_fav(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    did = int(callback.data.split(":")[2])
    dhikr = await session.get(Dhikr, did)
    if dhikr is None:
        await callback.answer("الذكر غير متاح.", show_alert=True)
        return
    fav = (
        await session.execute(
            select(Favorite).where(
                Favorite.user_id == db_user.id, Favorite.item_type == "dhikr", Favorite.item_id == str(did)
            )
        )
    ).scalar_one_or_none()
    if fav:
        await session.delete(fav)
        await callback.answer("أُزيل من المفضلة.")
    else:
        session.add(Favorite(
            user_id=db_user.id, item_type="dhikr", item_id=str(did),
            title=dhikr.text[:60], meta={"text": dhikr.text, "source": dhikr.source},
        ))
        await callback.answer("أُضيف إلى المفضلة ❤️")
    await adhkar_dhikr_view(callback, session, db_user)


@router.callback_query(F.data.startswith("ad:share:"))
async def adhkar_share(callback: CallbackQuery, session: AsyncSession) -> None:
    did = int(callback.data.split(":")[2])
    dhikr = await session.get(Dhikr, did)
    if dhikr is None:
        await callback.answer("الذكر غير متاح.", show_alert=True)
        return
    await callback.message.answer(
        f"📿 {html.escape(dhikr.text)}\n\n📚 {html.escape(dhikr.source)}\n— مجلس القراء",
    )
    await callback.answer("نُسخت الرسالة للمشاركة.")


# ── الورد اليومي ──
async def _get_or_create_wird(session: AsyncSession, db_user) -> DailyWird:
    row = (
        await session.execute(
            select(DailyWird).where(DailyWird.user_id == db_user.id, DailyWird.day == _today())
        )
    ).scalar_one_or_none()
    if row is None:
        row = DailyWird(user_id=db_user.id, day=_today(), pages_target=db_user.wird_pages_target or 1)
        session.add(row)
        await session.flush()
    return row


@router.callback_query(F.data == "ad:wird")
async def wird_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    wird = await _get_or_create_wird(session, db_user)
    streak = await wird_service.streak(session, db_user.id, wird.day)
    best = await wird_service.best_streak(session, db_user.id, wird.day)
    done = wird_service.is_done(wird)
    remaining = max(0, wird.pages_target - wird.pages_done)
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ قرأت صفحة (+1)", callback_data="ad:wird:inc")
    if not done:
        kb.button(text="🏁 أتممت ورد اليوم", callback_data="ad:wird:done")
    kb.button(text="🎯 الهدف اليومي", callback_data="ad:wird:target")
    kb.button(text="⏰ وقت التذكير", callback_data="ad:wird:time")
    kb.button(text=f"{'🔔 التذكير مفعّل' if db_user.notif_wird else '🔕 التذكير متوقف'}", callback_data="ad:wird:toggle")
    kb.button(text="📅 سجل الأيام", callback_data="ad:wird:history")
    kb.adjust(2)
    kb.row(*nav_kb("m:adhkar"))
    best_line = f" · أفضل سلسلة: {best} يوم" if best > streak else ""
    state_line = (
        "✅ أتممت ورد اليوم، بارك الله فيك."
        if done
        else f"⬜ باقي {remaining} صفحة لإتمام ورد اليوم."
    )
    text = (
        "🌅 <b>ورد اليوم</b>\n\n"
        f"📖 القرآن: {wird.pages_done} / {wird.pages_target} صفحة\n"
        f"🔥 سلسلتك: <b>{streak}</b> يوم{best_line}\n"
        f"{state_line}\n"
        f"⏰ وقت التذكير: {db_user.wird_reminder_time}\n"
        f"🔔 حالة التذكير: {'مفعّل' if db_user.notif_wird else 'متوقف'}\n\n"
        "السلسلة تكبر كل يوم تُتمّ فيه وردك، وتنكسر بيوم واحد بلا ورد."
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "ad:wird:inc")
async def wird_inc(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    wird = await _get_or_create_wird(session, db_user)
    wird.pages_done += 1
    db_user.last_page = min(604, max(1, db_user.last_page + 1))
    awarded = await wird_service.award_if_complete(session, db_user, wird)
    note = f" + {awarded} نقطة" if awarded else ""
    await callback.answer(f"✅ الإنجاز اليوم: {wird.pages_done}/{wird.pages_target}{note}")
    await wird_home(callback, session, db_user)


@router.callback_query(F.data == "ad:wird:done")
async def wird_done(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    """إغلاق ورد اليوم بضغطة واحدة، مع نقاط الإتمام مرة واحدة في اليوم."""
    await callback.answer()
    wird = await _get_or_create_wird(session, db_user)
    if not wird_service.is_done(wird):
        wird.pages_done = max(1, wird.pages_target)
    db_user.last_page = min(604, max(1, db_user.last_page))
    awarded = await wird_service.award_if_complete(session, db_user, wird)
    await record_event(session, db_user.id, "wird_done", wird.day.isoformat())
    if awarded:
        await callback.answer(f"🏁 أتممت ورد اليوم! + {awarded} نقطة")
    await wird_home(callback, session, db_user)


@router.callback_query(F.data == "ad:wird:toggle")
async def wird_toggle(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    db_user.notif_wird = not db_user.notif_wird
    await callback.answer("تم التحديث.")
    await wird_home(callback, session, db_user)


@router.callback_query(F.data == "ad:wird:target")
async def wird_target_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(AdhkarStates.wird_target)
    await callback.message.edit_text("🎯 كم صفحة من القرآن تهدف إلى قراءتها يوميًا؟ (1 - 60)", reply_markup=back_home("ad:wird"))


@router.message(AdhkarStates.wird_target, F.text)
async def wird_target_do(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    text = message.text.strip()
    if not text.isdigit() or not (1 <= int(text) <= 60):
        await message.answer("اكتب رقمًا بين 1 و60.")
        return
    await state.clear()
    db_user.wird_pages_target = int(text)
    wird = await _get_or_create_wird(session, db_user)
    wird.pages_target = int(text)
    await message.answer(f"✅ هدفك اليومي الآن {text} صفحة.", reply_markup=back_home("ad:wird"))


@router.callback_query(F.data == "ad:wird:time")
async def wird_time_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(AdhkarStates.wird_time)
    await callback.message.edit_text(
        "⏰ اكتب وقت التذكير بصيغة 24 ساعة، مثال: <code>17:00</code>", reply_markup=back_home("ad:wird")
    )


@router.message(AdhkarStates.wird_time, F.text)
async def wird_time_do(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    text = message.text.strip().replace("٠", "0").replace("١", "1").replace("٢", "2").replace("٣", "3").replace("٤", "4").replace("٥", "5").replace("٦", "6").replace("٧", "7").replace("٨", "8").replace("٩", "9")
    parts = text.split(":")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        await message.answer("صيغة غير صحيحة. مثال: 17:00")
        return
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        await message.answer("صيغة غير صحيحة. مثال: 17:00")
        return
    await state.clear()
    db_user.wird_reminder_time = f"{h:02d}:{m:02d}"
    await message.answer(f"✅ سيصلك تذكير الورد يوميًا في {db_user.wird_reminder_time} (بتوقيتك المحفوظ).", reply_markup=back_home("ad:wird"))


@router.callback_query(F.data == "ad:wird:history")
async def wird_history(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    rows = (
        await session.execute(
            select(DailyWird).where(DailyWird.user_id == db_user.id).order_by(DailyWird.day.desc()).limit(14)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    kb.row(*nav_kb("ad:wird"))
    if not rows:
        text = "📅 لا يوجد سجل بعد. ابدأ اليوم!"
    else:
        lines = ["📅 <b>سجل الورد (آخر 14 يومًا)</b>\n"]
        for r in rows:
            mark = "✅" if r.pages_done >= r.pages_target else "◻️"
            lines.append(f"{mark} {r.day.isoformat()} — {r.pages_done}/{r.pages_target} صفحة")
        text = "\n".join(lines)
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


# ── الإشعارات ──
@router.callback_query(F.data == "ad:notif")
async def notif_menu(callback: CallbackQuery, db_user) -> None:
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text=f"🔔 الإشعارات: {'مفعّلة' if db_user.notifications_enabled else 'متوقفة'}", callback_data="ad:notif:toggle:main")
    kb.button(text=f"🌅 أذكار الصباح: {'✅' if db_user.notif_morning else '❌'}", callback_data="ad:notif:toggle:morning")
    kb.button(text=f"🌇 أذكار المساء: {'✅' if db_user.notif_evening else '❌'}", callback_data="ad:notif:toggle:evening")
    kb.button(text=f"🌅 تذكير الورد: {'✅' if db_user.notif_wird else '❌'}", callback_data="ad:notif:toggle:wird")
    kb.button(text=f"🌙 أذكار النوم: {'✅' if db_user.notif_night else '❌'}", callback_data="ad:notif:toggle:night")
    kb.button(text=f"🕌 تنبيه الصلاة: {'✅' if db_user.notif_prayer else '❌'}", callback_data="ad:notif:toggle:prayer")
    periodic_on = (db_user.settings_json or {}).get("periodic_messages", True) is not False
    kb.button(text=f"✨ آية/دعاء/ذكر كل 4 ساعات: {'✅' if periodic_on else '❌'}", callback_data="ad:notif:toggle:periodic")
    kb.adjust(1)
    kb.row(*nav_kb("m:adhkar"))
    text = (
        "🔔 <b>إعدادات الإشعارات</b>\n\n"
        "اختر ما يصلك من تذكيرات. تُرسل التذكيرات حسب توقيتك المحفوظ "
        f"(<code>{html.escape(db_user.timezone)}</code>) وبحدود مهذبة لا تزعجك.\n\n"
        "الرسائل الدورية (آية أو دعاء أو ذكر أو حديث) تُرسل كل 4 ساعات: "
        "8 ص و12 ظ و4 ع و8 م، ولا تُرسل شيئًا من 10 م حتى 8 ص.\n\n"
        "وقت تذكير الورد الحالي: " + db_user.wird_reminder_time
    )
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("ad:notif:toggle:"))
async def notif_toggle(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    which = callback.data.split(":")[3]
    if which == "main":
        db_user.notifications_enabled = not db_user.notifications_enabled
    elif which == "morning":
        db_user.notif_morning = not db_user.notif_morning
    elif which == "evening":
        db_user.notif_evening = not db_user.notif_evening
    elif which == "wird":
        db_user.notif_wird = not db_user.notif_wird
    elif which == "night":
        db_user.notif_night = not db_user.notif_night
    elif which == "prayer":
        db_user.notif_prayer = not db_user.notif_prayer
    elif which == "periodic":
        settings = dict(db_user.settings_json or {})
        settings["periodic_messages"] = settings.get("periodic_messages", True) is False
        db_user.settings_json = settings
    await callback.answer("تم التحديث ✅")
    await notif_menu(callback, db_user)
