"""سجل العمليات الإدارية — كل عملية إدارية تُسجَّل."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import AuditLog


async def log_admin_action(
    session: AsyncSession,
    actor_id: int,
    action: str,
    target_id: str | int | None = None,
    details: dict | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_id=actor_id,
            action=action,
            target_id=str(target_id) if target_id is not None else None,
            details=details or {},
        )
    )
    await session.flush()
