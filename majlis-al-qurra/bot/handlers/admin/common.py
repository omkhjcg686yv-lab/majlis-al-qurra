"""أدوات مشتركة للوحة المالك: التحقق من الصلاحيات وجلب بيانات المشرف."""
from __future__ import annotations

from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config.settings import get_settings
from bot.database.models import Admin
from bot.security.permissions import has_permission, is_owner, permissions_for


async def get_admin(session: AsyncSession, user_id: int) -> Admin | None:
    return (
        await session.execute(
            select(Admin).where(Admin.user_id == user_id, Admin.is_active.is_(True))
        )
    ).scalar_one_or_none()


async def actor_context(session: AsyncSession, user_id: int) -> tuple[bool, str, set[str], Admin | None]:
    """يرجع (هل هو المالك، الدور، الصلاحيات، سجل المشرف)."""
    if is_owner(user_id):
        return True, "owner", {"*"}, None
    admin = await get_admin(session, user_id)
    if admin is None:
        return False, "", set(), None
    return False, admin.role, permissions_for(admin.role), admin


async def guard(event, session: AsyncSession, permission: str) -> bool:
    """يتحقق من الصلاحية؛ يرد برسالة رفض مناسبة إن لم تتوفر."""
    user_id = event.from_user.id if event.from_user else 0
    if get_settings().owner_id > 0:
        pass
    allowed = False
    if is_owner(user_id):
        allowed = True
    else:
        admin = await get_admin(session, user_id)
        if admin and has_permission(user_id, permission, admin.role, admin.permissions):
            allowed = True
    if allowed:
        return True
    if isinstance(event, CallbackQuery):
        await event.answer("⛔ غير مصرح لك بهذا الإجراء.", show_alert=True)
    elif isinstance(event, Message):
        await event.answer("⛔ غير مصرح لك بهذا الإجراء.")
    return False
