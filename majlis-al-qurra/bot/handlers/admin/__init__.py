"""تجميع مسارات لوحة المالك."""
from aiogram import Router

from bot.handlers.admin import admins, channels, content, exams, notify, panel, revenue, users


def build_admin_router() -> Router:
    root = Router(name="admin")
    root.include_router(panel.router)
    root.include_router(users.router)
    root.include_router(content.router)
    root.include_router(exams.router)
    root.include_router(channels.router)
    root.include_router(notify.router)
    root.include_router(admins.router)
    root.include_router(revenue.router)
    return root
