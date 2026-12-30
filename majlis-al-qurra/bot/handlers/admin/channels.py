"""لوحة المالك ← 📣 القنوات: إضافة قناة، اختيار المحتوى، الجدول، ونشر فوري.

كل الإعدادات في القاعدة، فلا تفقدها إعادة التشغيل. ولا نشر قبل التأكد أن
البوت أدمن في القناة وله حق النشر؛ وإن نقص شيء يُقال بالعربي ما ينقص.
"""
from __future__ import annotations

import html
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, ChatMemberUpdated, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config.settings import get_settings
from bot.database.models import ChannelFeed
from bot.handlers.admin.common import actor_context, guard
from bot.security.audit import log_admin_action
from bot.services import channel_service

logger = logging.getLogger(__name__)

router = Router(name="admin_channels")


class ChannelStates(StatesGroup):
    chat_ref = State()
    interval = State()
    daily_time = State()
    count = State()


def _back(target: str = "adm:channels") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data=target))
    return kb.as_markup()


def _status(feed: ChannelFeed) -> str:
    return "✅ شغالة" if feed.is_active else "⏸️ متوقفة"


def _kinds_text(feed: ChannelFeed) -> str:
    kinds = [channel_service.CONTENT_KINDS.get(k, k) for k in (feed.content_types or [])]
    return " · ".join(kinds) if kinds else "لا شيء"


def _schedule_text(feed: ChannelFeed) -> str:
    if feed.schedule_mode == "daily":
        return f"كل يوم الساعة {feed.daily_time}"
    return f"كل {feed.interval_hours} ساعة"


async def _list_view(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    feeds = await channel_service.list_feeds(session)
    lines = ["📣 <b>القنوات</b>\n"]
    kb = InlineKeyboardBuilder()
    if not feeds:
        lines.append(
            "مفيش قنوات مضافة لسه.\n\n"
            "١) اعمل قناة في تيليجرام.\n"
            "٢) ضيف البوت @MajlsAlQurraBot مشرف (أدمن) في القناة.\n"
            "٣) فعّل له صلاحية «نشر المنشورات».\n"
            "٤) ارجع هنا واضغط «➕ إضافة قناة»."
        )
    for feed in feeds:
        lines.append(
            f"<b>{html.escape(feed.title or str(feed.chat_id))}</b> — {_status(feed)}\n"
            f"   {_kinds_text(feed)} · {_schedule_text(feed)} · {feed.posts_per_run} منشور/دورة"
        )
        kb.button(
            text=f"⚙️ {feed.title or feed.chat_id}"[:60],
            callback_data=f"adm:ch:view:{feed.id}",
        )
    kb.button(text="➕ إضافة قناة", callback_data="adm:ch:add")
    kb.button(text="🔙 لوحة المالك", callback_data="adm:home")
    kb.adjust(1)
    return "\n".join(lines), kb.as_markup()


@router.callback_query(F.data == "adm:channels")
async def channels_home(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    await callback.answer()
    text, markup = await _list_view(session)
    await callback.message.edit_text(text, reply_markup=markup)


@router.callback_query(F.data == "adm:ch:add")
async def channels_add_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    await callback.answer()
    await state.set_state(ChannelStates.chat_ref)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:channels"))
    await callback.message.edit_text(
        "📣 <b>إضافة قناة</b>\n\n"
        "ابعت معرّف القناة في رسالة واحدة، بأي شكل من دول:\n"
        "• <code>@my_channel</code>\n"
        "• <code>-1001234567890</code>\n"
        "• <code>https://t.me/my_channel</code>\n\n"
        "قبل كده لازم يكون البوت أدمن في القناة وصلاحية «نشر المنشورات» مفعّلة.",
        reply_markup=kb.as_markup(),
    )


@router.message(ChannelStates.chat_ref, F.text)
async def channels_add_save(message: Message, state: FSMContext, session: AsyncSession, bot: Bot) -> None:
    if not await guard(message, session, "channels.manage"):
        return
    ref = channel_service.parse_chat_ref(message.text or "")
    if ref is None:
        await message.answer("الشكل مش مفهوم. ابعت @اسم_القناة أو -100… أو لينك t.me.")
        return
    rights = await channel_service.bot_rights(bot, ref, scope="channel")
    if not rights.get("ok"):
        await message.answer(
            f"⚠️ <b>مش هقدر أنشر في القناة دي</b>\n\n{channel_service.missing_text(rights)}\n\n"
            "ظبّط الصلاحيات وبعدين ابعت المعرّف تاني.",
            reply_markup=_back("adm:channels"),
        )
        return
    await state.clear()
    feed = await channel_service.ensure_feed(
        session,
        rights["chat_id"],
        title=rights.get("title") or "",
        username=rights.get("username"),
        owner_id=message.from_user.id,
    )
    await log_admin_action(
        session, message.from_user.id, "channel_add", target_id=str(feed.chat_id),
        details={"title": feed.title},
    )
    await session.commit()
    text, markup = await _feed_view(session, feed.id)
    await message.answer(
        "✅ اتضافت القناة. ظبّط المحتوى والجدول، وبعدين فعّلها.",
        reply_markup=_back("adm:channels"),
    )
    await message.answer(text, reply_markup=markup)


async def _feed_view(session: AsyncSession, feed_id: int) -> tuple[str, InlineKeyboardMarkup]:
    feed = await channel_service.get_feed(session, feed_id)
    if feed is None:
        return "القناة مش موجودة.", _back()
    lines = [
        f"📣 <b>{html.escape(feed.title or str(feed.chat_id))}</b>\n",
        f"الحالة: {_status(feed)}",
        f"المعرّف: <code>{feed.chat_id}</code>",
        f"المحتوى: {_kinds_text(feed)}",
        f"الجدول: {_schedule_text(feed)}",
        f"عدد المنشورات في الدورة: {feed.posts_per_run}",
        f"آخر نشر: {feed.last_published_at.strftime('%Y-%m-%d %H:%M') if feed.last_published_at else 'لسه مفيش'}",
        f"الدورة الجاية: {await channel_service.next_run_text(feed)}",
    ]
    if feed.last_error:
        lines.append(f"\n⚠️ آخر عطل: {html.escape(feed.last_error)}")
    kb = InlineKeyboardBuilder()
    kb.button(
        text="⏸️ إيقاف" if feed.is_active else "▶️ تشغيل",
        callback_data=f"adm:ch:toggle:{feed.id}",
    )
    kb.button(text="🚀 انشر دلوقتي", callback_data=f"adm:ch:publish:{feed.id}")
    kb.button(text="🔍 فحص الصلاحيات", callback_data=f"adm:ch:check:{feed.id}")
    kb.adjust(2)
    for kind, label in channel_service.CONTENT_KINDS.items():
        mark = "✅" if kind in (feed.content_types or []) else "▫️"
        kb.button(text=f"{mark} {label}", callback_data=f"adm:ch:kind:{feed.id}:{kind}")
    kb.adjust(2)
    kb.button(text="🕒 المعاد", callback_data=f"adm:ch:mode:{feed.id}")
    kb.button(text="🔢 عدد المنشورات", callback_data=f"adm:ch:count:{feed.id}")
    kb.button(text="🗑 حذف القناة", callback_data=f"adm:ch:del:{feed.id}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 القنوات", callback_data="adm:channels"))
    return "\n".join(lines), kb.as_markup()


@router.callback_query(F.data.startswith("adm:ch:view:"))
async def channel_view(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    await callback.answer()
    feed_id = int(callback.data.rsplit(":", 1)[1])
    text, markup = await _feed_view(session, feed_id)
    await callback.message.edit_text(text, reply_markup=markup)


@router.callback_query(F.data.startswith("adm:ch:toggle:"))
async def channel_toggle(callback: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    feed_id = int(callback.data.rsplit(":", 1)[1])
    feed = await channel_service.get_feed(session, feed_id)
    if feed is None:
        await callback.answer("القناة مش موجودة.", show_alert=True)
        return
    if not feed.is_active:
        rights = await channel_service.bot_rights(bot, feed.chat_id, scope="channel")
        if not rights.get("ok"):
            await callback.answer(
                "مش هقدر أشغّلها: " + " · ".join(rights.get("missing") or []),
                show_alert=True,
            )
            return
    feed.is_active = not feed.is_active
    if feed.is_active:
        feed.last_error = None
    await log_admin_action(
        session, callback.from_user.id, "channel_toggle", target_id=str(feed.chat_id),
        details={"active": feed.is_active},
    )
    await session.commit()
    await callback.answer("✅ شغالة" if feed.is_active else "⏸️ اتوقفت")
    text, markup = await _feed_view(session, feed_id)
    await callback.message.edit_text(text, reply_markup=markup)


@router.callback_query(F.data.startswith("adm:ch:kind:"))
async def channel_kind(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    _, _, _, feed_id, kind = callback.data.split(":")
    feed = await channel_service.get_feed(session, int(feed_id))
    if feed is None:
        await callback.answer("القناة مش موجودة.", show_alert=True)
        return
    if not channel_service.toggle_kind(feed, kind):
        await callback.answer("لازم يفضل نوع محتوى واحد على الأقل.", show_alert=True)
        return
    await session.commit()
    await callback.answer("تم")
    text, markup = await _feed_view(session, feed.id)
    await callback.message.edit_text(text, reply_markup=markup)


@router.callback_query(F.data.startswith("adm:ch:mode:"))
async def channel_mode(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    feed_id = int(callback.data.rsplit(":", 1)[1])
    feed = await channel_service.get_feed(session, feed_id)
    if feed is None:
        await callback.answer("القناة مش موجودة.", show_alert=True)
        return
    feed.schedule_mode = "daily" if feed.schedule_mode == "interval" else "interval"
    await session.commit()
    await callback.answer("تم: " + _schedule_text(feed))
    text, markup = await _feed_view(session, feed.id)
    await callback.message.edit_text(text, reply_markup=markup)


@router.callback_query(F.data.startswith("adm:ch:count:"))
async def channel_count_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    feed_id = int(callback.data.rsplit(":", 1)[1])
    await state.set_state(ChannelStates.count)
    await state.update_data(feed_id=feed_id)
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data=f"adm:ch:view:{feed_id}"))
    await callback.message.edit_text(
        "🔢 عدد المنشورات في كل دورة: ابعت رقم من 1 إلى 10.",
        reply_markup=kb.as_markup(),
    )


@router.message(ChannelStates.count, F.text)
async def channel_count_save(message: Message, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(message, session, "channels.manage"):
        return
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (1 <= int(raw) <= 10):
        await message.answer("ابعت رقم من 1 إلى 10.")
        return
    data = await state.get_data()
    feed = await channel_service.get_feed(session, int(data.get("feed_id") or 0))
    if feed is None:
        await state.clear()
        await message.answer("القناة مش موجودة.", reply_markup=_back())
        return
    feed.posts_per_run = int(raw)
    await session.commit()
    await state.clear()
    text, markup = await _feed_view(session, feed.id)
    await message.answer("✅ عدد المنشورات اتظبط.", reply_markup=_back(f"adm:ch:view:{feed.id}"))
    await message.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("adm:ch:publish:"))
async def channel_publish(callback: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    feed_id = int(callback.data.rsplit(":", 1)[1])
    feed = await channel_service.get_feed(session, feed_id)
    if feed is None:
        await callback.answer("القناة مش موجودة.", show_alert=True)
        return
    await callback.answer("بجرب أنشر…")
    result = await channel_service.publish_now(bot, session, feed, count=1)
    if result.get("ok"):
        published = result["published"][0]
        await callback.message.answer(
            f"✅ اتنشر في القناة: {html.escape(published.get('title') or published.get('kind') or '')}",
            reply_markup=_back(f"adm:ch:view:{feed.id}"),
        )
    else:
        await callback.message.answer(
            f"⚠️ مش اتنشر: {html.escape(result.get('error') or 'سبب غير معروف')}",
            reply_markup=_back(f"adm:ch:view:{feed.id}"),
        )


@router.callback_query(F.data.startswith("adm:ch:check:"))
async def channel_check(callback: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    feed_id = int(callback.data.rsplit(":", 1)[1])
    feed = await channel_service.get_feed(session, feed_id)
    if feed is None:
        await callback.answer("القناة مش موجودة.", show_alert=True)
        return
    rights = await channel_service.bot_rights(bot, feed.chat_id, scope="channel")
    await callback.answer(channel_service.missing_text(rights), show_alert=True)


@router.callback_query(F.data.startswith("adm:ch:del:"))
async def channel_delete_ask(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    feed_id = int(callback.data.rsplit(":", 1)[1])
    feed = await channel_service.get_feed(session, feed_id)
    if feed is None:
        await callback.answer("القناة مش موجودة.", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="🗑 أيوه احذف", callback_data=f"adm:ch:delok:{feed_id}")
    kb.button(text="🔙 رجوع", callback_data=f"adm:ch:view:{feed_id}")
    kb.adjust(2)
    await callback.answer()
    await callback.message.edit_text(
        f"تأكيد حذف القناة <b>{html.escape(feed.title or str(feed.chat_id))}</b> من البوت؟\n"
        "ده بيمنع النشر بس، مش بيمسح القناة نفسها.",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:ch:delok:"))
async def channel_delete(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "channels.manage"):
        return
    feed_id = int(callback.data.rsplit(":", 1)[1])
    feed = await channel_service.get_feed(session, feed_id)
    if feed is not None:
        await log_admin_action(
            session, callback.from_user.id, "channel_delete", target_id=str(feed.chat_id)
        )
        await session.delete(feed)
        await session.commit()
    await callback.answer("اتحذفت.")
    text, markup = await _list_view(session)
    await callback.message.edit_text(text, reply_markup=markup)


# ── إضافة تلقائية عند رفع البوت أدمن في قناة ──

@router.my_chat_member(F.chat.type == "channel")
async def channel_bot_added(update: ChatMemberUpdated, session: AsyncSession, bot: Bot) -> None:
    """البوت اترفع أدمن في قناة: نسجّل القناة ونقول للمالك يظبّط الجدول."""
    status = getattr(update.new_chat_member, "status", "")
    if status not in ("administrator", "creator"):
        return
    actor = update.from_user
    if actor is None:
        return
    is_admin, _, perms, admin = await actor_context(session, actor.id)
    allowed = is_admin or ("*" in perms) or ("channels.manage" in perms)
    if not allowed:
        logger.info("bot was added to channel %s by an unauthorized user", update.chat.id)
        return
    feed = await channel_service.ensure_feed(
        session,
        update.chat.id,
        title=update.chat.title or "",
        username=update.chat.username,
        owner_id=actor.id,
    )
    await log_admin_action(
        session, actor.id, "channel_detected", target_id=str(update.chat.id),
        details={"title": feed.title},
    )
    await session.commit()
    owner_id = get_settings().owner_id or actor.id
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="⚙️ ضبط القناة", callback_data=f"adm:ch:view:{feed.id}"))
    try:
        await bot.send_message(
            owner_id,
            "📣 <b>البوت بقى أدمن في قناة جديدة</b>\n\n"
            f"<b>{html.escape(feed.title or str(feed.chat_id))}</b>\n\n"
            "اختار المحتوى والجدول وفعّلها من لوحة المالك ← 📣 القنوات.",
            reply_markup=kb.as_markup(),
        )
    except Exception:  # noqa: BLE001 - فشل التنبيه لا يمنع التسجيل
        logger.warning("could not notify owner about the new channel %s", update.chat.id)
