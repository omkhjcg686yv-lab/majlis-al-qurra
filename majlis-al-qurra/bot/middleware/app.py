"""وسيط التطبيق: جلسة قاعدة البيانات، تسجيل المستخدم، الحظر، وحدود الطلبات."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update, User as TgUser
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bot.database.db import get_session_factory
from bot.database.models import User
from bot.security.permissions import is_owner
from bot.security.rate_limit import limiter

logger = logging.getLogger(__name__)


def _extract_user(event: TelegramObject) -> TgUser | None:
    if isinstance(event, Update):
        if event.message and event.message.from_user:
            return event.message.from_user
        if event.callback_query and event.callback_query.from_user:
            return event.callback_query.from_user
        if event.inline_query:
            return event.inline_query.from_user
        if event.my_chat_member:
            return event.my_chat_member.from_user
        return None
    if isinstance(event, (Message, CallbackQuery)):
        return event.from_user
    return None


def _touch_user(db_user: User, tg_user: TgUser) -> None:
    """تحديث بيانات الملف الشخصي وآخر ظهور لمستخدم موجود."""
    db_user.username = tg_user.username
    db_user.first_name = tg_user.first_name or ""
    db_user.last_name = tg_user.last_name
    db_user.last_active_at = datetime.now(timezone.utc)


def _extract_inner(event: TelegramObject) -> Message | CallbackQuery | None:
    if isinstance(event, Update):
        return event.message or event.callback_query
    if isinstance(event, (Message, CallbackQuery)):
        return event
    return None


class AppMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        session = get_session_factory()()
        tg_user = data.get("event_from_user") or _extract_user(event)
        inner = _extract_inner(event)
        try:
            db_user: User | None = None
            if tg_user is not None:
                db_user = await session.get(User, tg_user.id)
                if db_user is None:
                    new_user = User(
                        id=tg_user.id,
                        username=tg_user.username,
                        first_name=tg_user.first_name or "",
                        last_name=tg_user.last_name,
                        language_code=tg_user.language_code or "ar",
                    )
                    try:
                        # SAVEPOINT: تحديثان متزامنان لنفس المستخدم الجديد قد يقرآن None
                        # معًا، فيفشل الإدراج الثاني على المفتاح الأساسي. عندها نتراجع
                        # إلى نقطة الحفظ ونقرأ الصف الذي أنشأه التحديث الآخر بدلًا من
                        # إفشال التحديث بأكمله.
                        async with session.begin_nested():
                            session.add(new_user)
                            await session.flush()
                        db_user = new_user
                    except IntegrityError:
                        try:
                            session.expunge(new_user)
                        except Exception:
                            pass
                        db_user = await session.get(User, tg_user.id)
                        if db_user is None:
                            raise
                        _touch_user(db_user, tg_user)
                else:
                    _touch_user(db_user, tg_user)
                await session.flush()
                data["db_user"] = db_user

                if db_user.is_banned:
                    reason = f"\nالسبب: {db_user.ban_reason}" if db_user.ban_reason else ""
                    if isinstance(inner, CallbackQuery):
                        await inner.answer(f"🚫 حسابك محظور.{reason}", show_alert=True)
                    elif isinstance(inner, Message):
                        await inner.answer(f"🚫 حسابك محظور من استخدام البوت.{reason}")
                    await session.commit()
                    return None

                if not is_owner(tg_user.id) and not limiter.allow(tg_user.id):
                    if isinstance(inner, CallbackQuery):
                        await inner.answer("⌛️ الطلبات كثيرة جدًا، انتظر لحظة ثم أعد المحاولة.", show_alert=False)
                    elif isinstance(inner, Message):
                        await inner.answer("⌛️ الطلبات كثيرة جدًا، انتظر لحظة ثم أعد المحاولة.")
                    await session.commit()
                    return None

            data["session"] = session
            result = await handler(event, data)
            await session.commit()
            return result
        except Exception:
            await session.rollback()
            logger.exception("Unhandled error in handler")
            raise
        finally:
            await session.close()

