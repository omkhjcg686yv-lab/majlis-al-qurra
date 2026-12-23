from bot.config.settings import get_settings
from bot.security.audit import log_admin_action
from bot.security.permissions import (
    Role,
    can_manage_role,
    has_permission,
    is_owner,
    is_protected_owner,
    permissions_for,
)
from bot.security.rate_limit import RateLimiter


def _set_owner(monkeypatch, owner_id: int):
    monkeypatch.setenv("OWNER_ID", str(owner_id))
    get_settings.cache_clear()


def test_owner_is_determined_only_by_env(monkeypatch):
    _set_owner(monkeypatch, 555)
    assert is_owner(555) is True
    assert is_owner(556) is False
    assert is_protected_owner(555) is True
    assert is_protected_owner(556) is False
    _set_owner(monkeypatch, 0)
    assert is_owner(0) is False
    assert is_owner(555) is False


def test_role_least_privilege():
    assert permissions_for(Role.OWNER, owner=True) == {"*"}
    content = permissions_for(Role.CONTENT_ADMIN)
    assert "content.manage" in content
    assert "users.manage" not in content
    assert "notifications.send" not in content
    groups = permissions_for(Role.GROUPS_ADMIN)
    assert "groups.manage" in groups
    assert "content.manage" not in groups
    users = permissions_for(Role.USERS_ADMIN)
    assert "users.manage" in users
    assert "content.manage" not in users


def test_has_permission(monkeypatch):
    _set_owner(monkeypatch, 9)
    assert has_permission(9, "system.view") is True
    assert has_permission(10, "system.view", admin_role=Role.CONTENT_ADMIN) is False
    assert has_permission(10, "content.manage", admin_role=Role.CONTENT_ADMIN) is True
    assert has_permission(10, "users.manage", admin_role=Role.CONTENT_ADMIN, admin_permissions=["users.manage"]) is True


def test_owner_protection_and_role_hierarchy(monkeypatch):
    _set_owner(monkeypatch, 9)
    assert can_manage_role(9, None, Role.CO_OWNER) is True
    assert can_manage_role(9, None, Role.OWNER) is True
    assert can_manage_role(10, Role.CO_OWNER, Role.CONTENT_ADMIN) is True
    assert can_manage_role(10, Role.CO_OWNER, Role.OWNER) is False
    assert can_manage_role(10, Role.SUPER_ADMIN, Role.CONTENT_ADMIN) is False
    assert can_manage_role(10, Role.CONTENT_ADMIN, Role.CONTENT_ADMIN) is False


def test_rate_limiter():
    limiter = RateLimiter(limit=2, window_sec=60)
    assert limiter.allow(1) is True
    assert limiter.allow(1) is True
    assert limiter.allow(1) is False
    assert limiter.allow(2) is True
    limiter.reset(1)
    assert limiter.allow(1) is True


async def test_audit_log_written(session):
    await log_admin_action(session, 9, "test_action", target_id="42", details={"k": "v"})
    await session.commit()
    from sqlalchemy import select
    from bot.database.models import AuditLog
    row = (await session.execute(select(AuditLog))).scalar_one()
    assert row.actor_id == 9
    assert row.action == "test_action"
    assert row.target_id == "42"
