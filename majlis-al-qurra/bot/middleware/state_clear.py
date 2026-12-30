"""مسح حالة FSM عند الانتقال إلى قائمة رئيسية أو قسم أو لوحة المالك."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, TelegramObject


ADMIN_ROOT_CALLBACKS = {
    "adm:home", "adm:stats", "adm:users", "adm:notify", "adm:ai",
    "adm:admins", "adm:revenue", "adm:system", "adm:content", "adm:channels",
}


class ClearStateMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, CallbackQuery) and event.data:
            payload = event.data
            if payload.startswith("m:") or payload == "menu:main" or payload in ADMIN_ROOT_CALLBACKS:
                state = data.get("state")
                if state is not None:
                    await state.clear()
        return await handler(event, data)
