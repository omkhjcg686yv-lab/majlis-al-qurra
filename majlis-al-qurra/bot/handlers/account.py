"""حسابي وإعداداتي وإدارة البيانات الشخصية."""
from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import (
    Achievement,
    AIConversation,
    AIMessage,
    AIUsage,
    Bookmark,
    DailyWird,
    Favorite,
    GroupMember,
    Khatma,
    TasbihCounter,
    User,
    UserEvent,
)
from bot.keyboards.common import back_home, nav_kb
from bot.services import points_service
from bot.services.stats_service import record_event

router = Router(name="account")


@router.callback_query(F.data == "m:account")
async def account_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "account")
    name = " ".join(p for p in [db_user.first_name, db_user.last_name] if p) or "—"
    favs = (
        await session.execute(select(func.count(Favorite.id)).where(Favorite.user_id == db_user.id))
    ).scalar_one()
    khatmas = (
        await session.execute(
            select(func.count(Khatma.id)).where(Khatma.user_id == db_user.id, Khatma.is_active.is_(True))
        )
    ).scalar_one()
    joined = db_user.joined_at.strftime("%Y-%m-%d") if db_user.joined_at else "—"
    balance = await points_service.balance(session, db_user.id)
    invited = await points_service.referral_count(session, db_user.id)
    cfg = await points_service.settings(session)
    link = await points_service.share_link(callback.bot, db_user.id)
    text = (
        "⚙️ <b>حسابي وإعداداتي</b>\n\n"
        f"👤 الاسم: {html.escape(name)}\n"
        f"🆔 المعرّف: <code>{db_user.id}</code>\n"
        f"📅 تاريخ الانضمام: {joined}\n"
        f"🏙️ المدينة: {html.escape(db_user.city)}\n"
        f"🕰️ المنطقة الزمنية: {html.escape(db_user.timezone)}\n"
        f"❤️ المفضلة: {favs} · 📿 ختمات نشطة: {khatmas}\n"
        f"💰 نقاطي: <b>{balance}</b> · 👥 أصدقاء دعوتهم: <b>{invited}</b>\n\n"
        f"🎁 رابط دعوتك (كل صديق جديد: +{cfg['referral_reward']} نقطة):\n"
        f"<code>{html.escape(link)}</code>\n"
    )
    kb = InlineKeyboardBuilder()
    kb.button(
        text="🎁 ادعُ صديقًا",
        url=f"https://t.me/share/url?url={link}&text=جرّب بوت مجلس القراء",
    )
    kb.button(text="🔔 الإشعارات", callback_data="ad:notif")
    kb.button(text="🏙️ المدينة والمنطقة الزمنية", callback_data="pr:city")
    kb.button(text="🕌 مواقيت الصلاة", callback_data="m:prayer")
    kb.button(text="❤️ المفضلة", callback_data="m:favorites")
    kb.button(text="🗑️ حذف بياناتي", callback_data="ac:del_confirm")
    kb.adjust(2)
    kb.row(*nav_kb("menu:main"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "ac:del_confirm")
async def account_delete_confirm(callback: CallbackQuery) -> None:
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="⚠️ نعم، احذف بياناتي", callback_data="ac:del_yes"),
        InlineKeyboardButton(text="↩️ إلغاء", callback_data="m:account"),
    )
    await callback.message.edit_text(
        "🗑️ <b>حذف البيانات</b>\n\n"
        "سيتم حذف: ملفك الشخصي، مفضلتك، علاماتك، ختماتك، وردك اليومي، "
        "عدّادات التسبيح، محادثاتك مع المساعد الذكي، وعضويتك في المجموعات.\n\n"
        "هذا الإجراء نهائي ولا يمكن التراجع عنه. هل أنت متأكد؟",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "ac:del_yes")
async def account_delete_yes(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    uid = db_user.id
    conv_ids = (
        await session.execute(select(AIConversation.id).where(AIConversation.user_id == uid))
    ).scalars().all()
    if conv_ids:
        await session.execute(delete(AIMessage).where(AIMessage.conversation_id.in_(conv_ids)))
    for model in (
        AIConversation, AIUsage, Favorite, Bookmark, Khatma, DailyWird, TasbihCounter,
        Achievement, GroupMember, UserEvent,
    ):
        await session.execute(delete(model).where(model.user_id == uid))
    await session.execute(delete(User).where(User.id == uid))
    await session.commit()
    await callback.answer("تم حذف بياناتك.")
    await callback.message.edit_text(
        "✅ <b>حُذفت بياناتك</b>\n\n"
        "تم حذف جميع بياناتك من قاعدة البيانات. يمكنك العودة في أي وقت عبر /start "
        "لبدء حساب جديد من الصفر.",
        reply_markup=None,
    )
