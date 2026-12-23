"""لوحة المالك: إدارة المشرفين وسجل التدقيق."""
from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config.settings import get_settings
from bot.database.models import Admin
from bot.handlers.admin.common import guard
from bot.security.audit import log_admin_action
from bot.security.permissions import (
    ROLE_TITLES,
    Role,
    can_manage_role,
    is_owner,
    is_protected_owner,
    permissions_for,
)

router = Router(name="admin_admins")

ASSIGNABLE_ROLES: list[str] = [
    Role.CO_OWNER,
    Role.SUPER_ADMIN,
    Role.CONTENT_ADMIN,
    Role.GROUPS_ADMIN,
    Role.USERS_ADMIN,
    Role.CONTESTS_ADMIN,
]


class AdminStates(StatesGroup):
    add_id = State()


@router.callback_query(F.data == "adm:admins")
async def admin_admins(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "admins.view"):
        return
    await callback.answer()
    owner_id = get_settings().owner_id
    rows = (
        await session.execute(select(Admin).where(Admin.is_active.is_(True)).order_by(Admin.id))
    ).scalars().all()
    lines = [
        "🛡️ <b>إدارة المشرفين</b>\n",
        f"👑 المالك الأساسي (محمي): <code>{owner_id}</code>" if owner_id else "⚠️ OWNER_ID غير مضبوط في البيئة",
    ]
    kb = InlineKeyboardBuilder()
    for a in rows:
        title = ROLE_TITLES.get(a.role, a.role)
        lines.append(f"• <code>{a.user_id}</code> — {title}")
        if is_owner(callback.from_user.id) and not is_protected_owner(a.user_id):
            kb.button(text=f"🗑️ إزالة {a.user_id}", callback_data=f"adm:admins:rm:{a.user_id}")
    if not rows:
        lines.append("لا يوجد مشرفون مضافون بعد.")
    if is_owner(callback.from_user.id):
        kb.button(text="➕ إضافة مشرف", callback_data="adm:admins:add")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="📋 سجل التدقيق", callback_data="adm:system:audit"))
    kb.row(InlineKeyboardButton(text="🔙 لوحة المالك", callback_data="adm:home"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data == "adm:admins:add")
async def admin_admins_add_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not is_owner(callback.from_user.id):
        await guard(callback, session, "admins.manage")
        return
    await callback.answer()
    await state.set_state(AdminStates.add_id)
    await callback.message.edit_text(
        "➕ أرسل رقم ID المستخدم الذي تريد إضافته مشرفًا:",
        reply_markup=InlineKeyboardBuilder().row(
            InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:admins")
        ).as_markup(),
    )


@router.message(AdminStates.add_id, F.text)
async def admin_admins_add_id(message: Message, state: FSMContext, session: AsyncSession) -> None:
    if not is_owner(message.from_user.id):
        return
    raw = message.text.strip()
    if not raw.isdigit():
        await message.answer("أرسل رقم ID صحيحًا.")
        return
    uid = int(raw)
    if is_protected_owner(uid):
        await message.answer("👑 المالك الأساسي محمي ولا يُضاف كصلاحية منفصلة.")
        return
    await state.update_data(target_id=uid)
    kb = InlineKeyboardBuilder()
    for role in ASSIGNABLE_ROLES:
        kb.button(text=f"{ROLE_TITLES[role]}", callback_data=f"adm:admins:setrole:{role}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:admins"))
    await message.answer(f"اختر دور المشرف للمستخدم <code>{uid}</code>:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:admins:setrole:"))
async def admin_admins_setrole(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not is_owner(callback.from_user.id):
        await callback.answer("⛔ غير مصرح.", show_alert=True)
        return
    role = callback.data.split(":")[3]
    data = await state.get_data()
    uid = data.get("target_id")
    if uid is None or role not in ASSIGNABLE_ROLES:
        await callback.answer("انتهت الجلسة.", show_alert=True)
        return
    if is_protected_owner(uid):
        await callback.answer("المالك الأساسي محمي.", show_alert=True)
        return
    existing = (
        await session.execute(select(Admin).where(Admin.user_id == uid))
    ).scalar_one_or_none()
    if existing:
        existing.role = role
        existing.is_active = True
        existing.permissions = sorted(permissions_for(role))
    else:
        session.add(
            Admin(
                user_id=uid,
                role=role,
                permissions=sorted(permissions_for(role)),
                added_by=callback.from_user.id,
                is_active=True,
            )
        )
    await state.clear()
    await log_admin_action(session, callback.from_user.id, "admin_add", target_id=uid, details={"role": role})
    await callback.answer("✅ تم.")
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 المشرفون", callback_data="adm:admins"))
    await callback.message.edit_text(
        f"✅ أصبح المستخدم <code>{uid}</code> مشرفًا بدور: {ROLE_TITLES[role]}.\n"
        "صلاحياته محدودة بأقل صلاحية لازمة لهذا الدور، وكل إجراءاته تُسجَّل.",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:admins:rm:"))
async def admin_admins_remove(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_owner(callback.from_user.id):
        await callback.answer("⛔ غير مصرح.", show_alert=True)
        return
    uid = int(callback.data.split(":")[3])
    if is_protected_owner(uid):
        await callback.answer("👑 المالك الأساسي محمي ولا يمكن إزالته.", show_alert=True)
        return
    admin = (
        await session.execute(select(Admin).where(Admin.user_id == uid))
    ).scalar_one_or_none()
    if admin is None:
        await callback.answer("المشرف غير موجود.", show_alert=True)
        return
    admin.is_active = False
    await log_admin_action(session, callback.from_user.id, "admin_remove", target_id=uid)
    await callback.answer("أُزيلت صلاحيات المشرف.")
    await admin_admins(callback, session)
