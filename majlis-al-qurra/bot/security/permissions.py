"""نظام الأدوار والصلاحيات — مبني على OWNER_ID وليس على الاسم أو اسم المستخدم."""
from __future__ import annotations

from enum import StrEnum

from bot.config.settings import get_settings


class Role(StrEnum):
    OWNER = "owner"
    CO_OWNER = "co_owner"
    SUPER_ADMIN = "super_admin"
    CONTENT_ADMIN = "content_admin"
    GROUPS_ADMIN = "groups_admin"
    USERS_ADMIN = "users_admin"
    CONTESTS_ADMIN = "contests_admin"


ROLE_TITLES: dict[str, str] = {
    Role.OWNER: "المالك الأساسي",
    Role.CO_OWNER: "مالك مساعد",
    Role.SUPER_ADMIN: "مشرف عام",
    Role.CONTENT_ADMIN: "مشرف محتوى",
    Role.GROUPS_ADMIN: "مشرف مجموعات",
    Role.USERS_ADMIN: "مشرف مستخدمين",
    Role.CONTESTS_ADMIN: "مشرف مسابقات",
}

# كل دور يحصل على أقل صلاحيات لازمة (مبدأ أقل صلاحية)
ROLE_PERMISSIONS: dict[str, set[str]] = {
    Role.OWNER: {"*"},
    Role.CO_OWNER: {
        "stats.view", "users.view", "users.manage", "users.message",
        "content.view", "content.manage", "notifications.send",
        "ai.manage", "admins.view", "revenue.view", "system.view",
        "channels.manage",
    },
    Role.SUPER_ADMIN: {
        "stats.view", "users.view", "users.manage", "users.message",
        "content.view", "content.manage", "notifications.send",
        "admins.view", "system.view", "channels.manage",
    },
    Role.CONTENT_ADMIN: {"content.view", "content.manage", "stats.view"},
    Role.GROUPS_ADMIN: {"groups.view", "groups.manage", "users.view"},
    Role.USERS_ADMIN: {"users.view", "users.manage", "users.message", "stats.view"},
    Role.CONTESTS_ADMIN: {"contests.view", "contests.manage"},
}


def is_owner(user_id: int) -> bool:
    """المالك الأساسي يُحدَّد حصريًا من متغير البيئة OWNER_ID."""
    owner_id = get_settings().owner_id
    return owner_id > 0 and user_id == owner_id


def is_protected_owner(user_id: int) -> bool:
    """حماية المالك الأساسي: لا يُحذف ولا تُنقص صلاحياته ولا يُعدَّل من أي جهة."""
    return is_owner(user_id)


def permissions_for(role: str | None, *, owner: bool = False) -> set[str]:
    if owner:
        return {"*"}
    if not role:
        return set()
    return set(ROLE_PERMISSIONS.get(role, set()))


def has_permission(
    user_id: int,
    permission: str,
    admin_role: str | None = None,
    admin_permissions: list[str] | None = None,
) -> bool:
    if is_owner(user_id):
        return True
    perms = permissions_for(admin_role)
    perms |= set(admin_permissions or [])
    return "*" in perms or permission in perms


def can_manage_role(actor_id: int, actor_role: str | None, target_role: str | None) -> bool:
    """لا يدير المشرف إلا من هو أدنى منه، والمالك الأساسي أبدًا."""
    if is_owner(actor_id):
        return True
    if target_role == Role.OWNER:
        return False
    if actor_role == Role.CO_OWNER:
        return target_role in {
            Role.SUPER_ADMIN, Role.CONTENT_ADMIN, Role.GROUPS_ADMIN,
            Role.USERS_ADMIN, Role.CONTESTS_ADMIN,
        }
    return False
