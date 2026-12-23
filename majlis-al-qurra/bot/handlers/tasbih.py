"""قسم المسبحة الإلكترونية."""
from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import TasbihCounter
from bot.keyboards.common import back_home, nav_kb
from bot.services.stats_service import record_event

router = Router(name="tasbih")

DEFAULT_COUNTERS: list[tuple[str, str, int]] = [
    ("subhanallah", "سبحان الله", 33),
    ("alhamdulillah", "الحمد لله", 33),
    ("allahuakbar", "الله أكبر", 33),
    ("istighfar", "أستغفر الله", 100),
    ("salawat", "الصلاة على النبي ﷺ", 100),
]


class TasbihStates(StatesGroup):
    goal = State()
    new_label = State()
    new_goal = State()


async def _ensure_counters(session: AsyncSession, db_user) -> list[TasbihCounter]:
    rows = (
        await session.execute(select(TasbihCounter).where(TasbihCounter.user_id == db_user.id))
    ).scalars().all()
    existing = {r.key for r in rows}
    changed = False
    for key, label, goal in DEFAULT_COUNTERS:
        if key not in existing:
            session.add(TasbihCounter(user_id=db_user.id, key=key, label=label, daily_goal=goal))
            changed = True
    if changed:
        await session.flush()
        rows = (
            await session.execute(select(TasbihCounter).where(TasbihCounter.user_id == db_user.id))
        ).scalars().all()
    return list(rows)


def _active(rows: list[TasbihCounter], db_user) -> TasbihCounter:
    prefs = db_user.settings_json or {}
    active_key = prefs.get("tasbih_active")
    for r in rows:
        if r.key == active_key:
            return r
    return rows[0]


@router.callback_query(F.data == "m:tasbih")
async def tasbih_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "tasbih")
    rows = await _ensure_counters(session, db_user)
    active = _active(rows, db_user)
    await _show_counter(callback.message, rows, active, db_user, edit=True)


async def _show_counter(message, rows: list[TasbihCounter], active: TasbihCounter, db_user, edit: bool) -> None:
    text = (
        f"📿 <b>{html.escape(active.label)}</b>\n\n"
        f"العدّاد الحالي: <b>{active.count}</b>\n"
        f"الهدف اليومي: {active.daily_goal}\n"
        f"إجمالي التسبيحات: {active.total_count}\n"
        + ("✅ أكملت الهدف — تقبّل الله!" if active.count >= active.daily_goal else "")
    )
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="➕ سبّح (+1)", callback_data="tb:inc"),
        InlineKeyboardButton(text="🔄 تصفير", callback_data="tb:reset"),
    )
    kb.row(
        InlineKeyboardButton(text="🎯 الهدف اليومي", callback_data="tb:goal"),
        InlineKeyboardButton(text="📊 إحصائياتي", callback_data="tb:stats"),
    )
    kb.button(text="✏️ عدّاد مخصص جديد", callback_data="tb:new")
    kb.adjust(2)
    for r in rows[:8]:
        mark = "•" if r.key == active.key else ""
        kb.button(text=f"{mark} {r.label} ({r.count})", callback_data=f"tb:switch:{r.key}")
    kb.adjust(2)
    kb.row(*nav_kb("menu:main"))
    if edit:
        await message.edit_text(text, reply_markup=kb.as_markup())
    else:
        await message.answer(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "tb:inc")
async def tasbih_inc(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    rows = await _ensure_counters(session, db_user)
    active = _active(rows, db_user)
    active.count += 1
    active.total_count += 1
    await record_event(session, db_user.id, "tasbih", active.key)
    await callback.answer(f"📿 {active.count}")
    await _show_counter(callback.message, rows, active, db_user, edit=True)


@router.callback_query(F.data == "tb:reset")
async def tasbih_reset(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    rows = await _ensure_counters(session, db_user)
    active = _active(rows, db_user)
    active.count = 0
    await callback.answer("أُعيد ضبط العدّاد.")
    await _show_counter(callback.message, rows, active, db_user, edit=True)


@router.callback_query(F.data.startswith("tb:switch:"))
async def tasbih_switch(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    key = callback.data.split(":", 2)[2]
    rows = await _ensure_counters(session, db_user)
    found = next((r for r in rows if r.key == key), None)
    if found is None:
        await callback.answer("العدّاد غير موجود.", show_alert=True)
        return
    prefs = dict(db_user.settings_json or {})
    prefs["tasbih_active"] = key
    db_user.settings_json = prefs
    await callback.answer(f"تم اختيار: {found.label}")
    await _show_counter(callback.message, rows, found, db_user, edit=True)


@router.callback_query(F.data == "tb:goal")
async def tasbih_goal_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(TasbihStates.goal)
    await callback.message.edit_text("🎯 اكتب الهدف اليومي للعدّاد الحالي (رقم):", reply_markup=back_home("m:tasbih"))


@router.message(TasbihStates.goal, F.text)
async def tasbih_goal_do(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    if not message.text.strip().isdigit() or not (1 <= int(message.text.strip()) <= 100000):
        await message.answer("اكتب رقمًا صحيحًا موجبًا.")
        return
    await state.clear()
    rows = await _ensure_counters(session, db_user)
    active = _active(rows, db_user)
    active.daily_goal = int(message.text.strip())
    await message.answer(f"✅ الهدف اليومي لـ«{active.label}» أصبح {active.daily_goal}.", reply_markup=back_home("m:tasbih"))


@router.callback_query(F.data == "tb:new")
async def tasbih_new_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(TasbihStates.new_label)
    await callback.message.edit_text("✏️ اكتب نص الذكر للعدّاد الجديد (مثال: لا حول ولا قوة إلا بالله):", reply_markup=back_home("m:tasbih"))


@router.message(TasbihStates.new_label, F.text)
async def tasbih_new_label(message: Message, state: FSMContext) -> None:
    label = message.text.strip()[:60]
    if len(label) < 2:
        await message.answer("اكتب نص ذكر واضح.")
        return
    await state.update_data(new_label=label)
    await state.set_state(TasbihStates.new_goal)
    await message.answer("🎯 اكتب الهدف اليومي للعدّاد الجديد (رقم):")


@router.message(TasbihStates.new_goal, F.text)
async def tasbih_new_goal(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    text = message.text.strip()
    if not text.isdigit() or not (1 <= int(text) <= 100000):
        await message.answer("اكتب رقمًا صحيحًا موجبًا.")
        return
    data = await state.get_data()
    label = data.get("new_label", "ذكر")
    await state.clear()
    key = f"custom_{abs(hash((db_user.id, label))) % 10**8}"
    existing = (
        await session.execute(select(TasbihCounter).where(TasbihCounter.user_id == db_user.id, TasbihCounter.key == key))
    ).scalar_one_or_none()
    if existing is None:
        session.add(TasbihCounter(user_id=db_user.id, key=key, label=label, daily_goal=int(text)))
        await session.flush()
    prefs = dict(db_user.settings_json or {})
    prefs["tasbih_active"] = key
    db_user.settings_json = prefs
    await message.answer(f"✅ أُنشئ عدّاد «{label}» بهدف {text}.", reply_markup=back_home("m:tasbih"))


@router.callback_query(F.data == "tb:stats")
async def tasbih_stats(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    rows = await _ensure_counters(session, db_user)
    lines = ["📊 <b>إحصائيات المسبحة</b>\n"]
    total = 0
    for r in rows:
        lines.append(f"• {html.escape(r.label)}: {r.total_count} (اليوم {r.count}/{r.daily_goal})")
        total += r.total_count
    lines.append(f"\nالإجمالي الكلي: <b>{total}</b>")
    kb = InlineKeyboardBuilder()
    kb.row(*nav_kb("m:tasbih"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())
