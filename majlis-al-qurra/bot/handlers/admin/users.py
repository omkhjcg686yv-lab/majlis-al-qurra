"""لوحة المالك: إدارة المستخدمين."""
from __future__ import annotations

import html
import json

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Favorite, User, UserEvent
from bot.handlers.admin.common import guard
from bot.keyboards.common import confirm_kb, paginate_kb
from bot.security.audit import log_admin_action

router = Router(name="admin_users")

PAGE_SIZE = 8


class UserAdminStates(StatesGroup):
    search = State()
    message = State()


async def _user_card(session: AsyncSession, uid: int) -> tuple[str, str | None]:
    user = await session.get(User, uid)
    if user is None:
        return f"❌ لا يوجد مستخدم بالمعرّف <code>{uid}</code>.", None
    events = (
        await session.execute(select(func.count(UserEvent.id)).where(UserEvent.user_id == uid))
    ).scalar_one()
    name = " ".join(p for p in [user.first_name, user.last_name] if p) or "—"
    joined = user.joined_at.strftime("%Y-%m-%d") if user.joined_at else "—"
    last = user.last_active_at.strftime("%Y-%m-%d %H:%M") if user.last_active_at else "—"
    lines = [
        f"👤 <b>{html.escape(name)}</b>",
        f"🆔 <code>{user.id}</code>",
        f"📅 الانضمام: {joined}",
        f"🕒 آخر نشاط: {last}",
        f"🏙️ المدينة: {html.escape(user.city)} · 🕰️ {html.escape(user.timezone)}",
        f"📨 الأحداث: {events}",
        f"🚫 محظور: {'نعم — ' + html.escape(user.ban_reason or '') if user.is_banned else 'لا'}",
        f"🔔 الإشعارات: {'مفعّلة' if user.notifications_enabled else 'معطّلة'}",
    ]
    kb = InlineKeyboardBuilder()
    if user.is_banned:
        kb.button(text="✅ فك الحظر", callback_data=f"adm:user:unban_yes:{uid}")
    else:
        kb.button(text="🚫 حظر المستخدم", callback_data=f"adm:user:ban:{uid}")
    kb.button(text="✉️ مراسلة المستخدم", callback_data=f"adm:user:msg:{uid}")
    kb.button(text="📤 تصدير إحصائيات", callback_data=f"adm:user:export:{uid}")
    kb.button(text="🔙 رجوع", callback_data="adm:users")
    kb.adjust(2)
    return "\n".join(lines), kb.as_markup()


@router.callback_query(F.data == "adm:users")
async def admin_users(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "users.view"):
        return
    await callback.answer()
    total = (await session.execute(select(func.count(User.id)))).scalar_one()
    banned = (
        await session.execute(select(func.count(User.id)).where(User.is_banned.is_(True)))
    ).scalar_one()
    kb = InlineKeyboardBuilder()
    kb.button(text="🔍 بحث بالمعرّف", callback_data="adm:users:search")
    kb.button(text="🆕 أحدث المستخدمين", callback_data="adm:users:recent:0")
    kb.button(text="🔥 الأكثر نشاطًا", callback_data="adm:users:top")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 لوحة المالك", callback_data="adm:home"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(
        f"👤 <b>إدارة المستخدمين</b>\n\nإجمالي المستخدمين: <b>{total}</b>\nالمحظورون: {banned}\n\n"
        "ابحث عن مستخدم برقمه (ID) أو تصفّح القوائم:",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "adm:users:search")
async def admin_users_search_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "users.view"):
        return
    await callback.answer()
    await state.set_state(UserAdminStates.search)
    await callback.message.edit_text(
        "🔍 أرسل رقم ID المستخدم (أرقام فقط):",
        reply_markup=InlineKeyboardBuilder().row(
            InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:users")
        ).as_markup(),
    )


@router.message(UserAdminStates.search, F.text)
async def admin_users_search_do(message: Message, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(message, session, "users.view"):
        return
    raw = message.text.strip()
    if not raw.isdigit():
        await message.answer("❌ أرسل رقم ID صحيحًا (أرقام فقط).")
        return
    await state.clear()
    text_card, markup = await _user_card(session, int(raw))
    if markup is None:
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:users"))
        await message.answer(text_card, reply_markup=kb.as_markup())
    else:
        await message.answer(text_card, reply_markup=markup)


@router.callback_query(F.data.startswith("adm:users:recent:"))
async def admin_users_recent(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "users.view"):
        return
    await callback.answer()
    page = int(callback.data.split(":")[3])
    total = (await session.execute(select(func.count(User.id)))).scalar_one()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    rows = (
        await session.execute(
            select(User).order_by(User.joined_at.desc()).offset(page * PAGE_SIZE).limit(PAGE_SIZE)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    if not rows:
        text = "لا يوجد مستخدمون بعد."
    else:
        text = f"🆕 <b>أحدث المستخدمين</b> ({page + 1}/{pages})\nاختر مستخدمًا:"
        for u in rows:
            name = " ".join(p for p in [u.first_name, u.last_name] if p) or str(u.id)
            flag = " 🚫" if u.is_banned else ""
            kb.button(text=f"{name}{flag}", callback_data=f"adm:user:view:{u.id}")
        kb.adjust(1)
    kb.row(*paginate_kb("adm:users:recent", page, pages, back="adm:users"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "adm:users:top")
async def admin_users_top(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "users.view"):
        return
    await callback.answer()
    rows = (
        await session.execute(
            select(UserEvent.user_id, func.count(UserEvent.id).label("c"))
            .group_by(UserEvent.user_id).order_by(func.count(UserEvent.id).desc()).limit(10)
        )
    ).all()
    lines = ["🔥 <b>الأكثر نشاطًا</b>\n"]
    kb = InlineKeyboardBuilder()
    if not rows:
        lines.append("لا توجد أحداث مسجلة بعد.")
    for uid, cnt in rows:
        u = await session.get(User, uid)
        name = (" ".join(p for p in [u.first_name, u.last_name] if p) if u else str(uid)) or str(uid)
        lines.append(f"• {html.escape(name)} (<code>{uid}</code>): {cnt} حدثًا")
        kb.button(text=f"{name} — {cnt}", callback_data=f"adm:user:view:{uid}")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:users"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:user:view:"))
async def admin_user_view(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "users.view"):
        return
    await callback.answer()
    uid = int(callback.data.split(":")[3])
    text_card, markup = await _user_card(session, uid)
    if markup is None:
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:users"))
        markup = kb.as_markup()
    await callback.message.edit_text(text_card, reply_markup=markup)


@router.callback_query(F.data.startswith("adm:user:ban:"))
async def admin_user_ban_confirm(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "users.manage"):
        return
    await callback.answer()
    uid = int(callback.data.split(":")[3])
    await callback.message.edit_text(
        f"🚫 تأكيد حظر المستخدم <code>{uid}</code>؟ لن يستطيع استخدام البوت حتى فك الحظر.",
        reply_markup=confirm_kb(f"adm:user:ban_yes:{uid}", f"adm:user:view:{uid}"),
    )


@router.callback_query(F.data.startswith("adm:user:ban_yes:"))
async def admin_user_ban_yes(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "users.manage"):
        return
    uid = int(callback.data.split(":")[3])
    user = await session.get(User, uid)
    if user is None:
        await callback.answer("المستخدم غير موجود.", show_alert=True)
        return
    user.is_banned = True
    user.ban_reason = "حظر من لوحة المالك"
    await log_admin_action(session, callback.from_user.id, "user_ban", target_id=uid)
    await callback.answer("تم الحظر.")
    text_card, markup = await _user_card(session, uid)
    await callback.message.edit_text(text_card, reply_markup=markup)


@router.callback_query(F.data.startswith("adm:user:unban_yes:"))
async def admin_user_unban(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "users.manage"):
        return
    uid = int(callback.data.split(":")[3])
    user = await session.get(User, uid)
    if user is None:
        await callback.answer("المستخدم غير موجود.", show_alert=True)
        return
    user.is_banned = False
    user.ban_reason = None
    await log_admin_action(session, callback.from_user.id, "user_unban", target_id=uid)
    await callback.answer("تم فك الحظر.")
    text_card, markup = await _user_card(session, uid)
    await callback.message.edit_text(text_card, reply_markup=markup)


@router.callback_query(F.data.startswith("adm:user:msg:"))
async def admin_user_msg_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "users.message"):
        return
    await callback.answer()
    uid = int(callback.data.split(":")[3])
    await state.set_state(UserAdminStates.message)
    await state.update_data(target_uid=uid)
    await callback.message.edit_text(
        f"✉️ اكتب الرسالة التي ستُرسل إلى المستخدم <code>{uid}</code> عبر البوت:",
        reply_markup=InlineKeyboardBuilder().row(
            InlineKeyboardButton(text="🔙 رجوع", callback_data=f"adm:user:view:{uid}")
        ).as_markup(),
    )


@router.message(UserAdminStates.message, F.text)
async def admin_user_msg_send(message: Message, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(message, session, "users.message"):
        return
    text_msg = message.text.strip()
    if not text_msg:
        return
    data = await state.get_data()
    uid = int(data.get("target_uid", 0))
    await state.clear()
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data=f"adm:user:view:{uid}"))
    try:
        await message.bot.send_message(uid, f"📩 <b>رسالة من إدارة مجلس القراء</b>\n\n{html.escape(text_msg)}")
        await log_admin_action(session, message.from_user.id, "user_message", target_id=uid)
        await message.answer("✅ أُرسلت الرسالة.", reply_markup=kb.as_markup())
    except Exception as exc:
        await message.answer(f"⚠️ لم تُرسل الرسالة (ربما حظر المستخدم البوت): {html.escape(str(exc))}", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:user:export:"))
async def admin_user_export(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "users.view"):
        return
    await callback.answer()
    uid = int(callback.data.split(":")[3])
    user = await session.get(User, uid)
    if user is None:
        await callback.answer("المستخدم غير موجود.", show_alert=True)
        return
    events = (
        await session.execute(
            select(UserEvent.event, func.count(UserEvent.id))
            .where(UserEvent.user_id == uid).group_by(UserEvent.event)
        )
    ).all()
    fav_count = (
        await session.execute(select(func.count(Favorite.id)).where(Favorite.user_id == uid))
    ).scalar_one()
    payload = {
        "user_id": user.id,
        "joined_at": user.joined_at.isoformat() if user.joined_at else None,
        "last_active_at": user.last_active_at.isoformat() if user.last_active_at else None,
        "is_banned": user.is_banned,
        "events": {e: c for e, c in events},
        "favorites_count": fav_count,
    }
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    await callback.message.answer_document(
        BufferedInputFile(raw, filename=f"user_{uid}_stats.json"),
        caption="📤 إحصائيات غير حساسة للمستخدم (بدون بيانات شخصية حسّاسة).",
    )
