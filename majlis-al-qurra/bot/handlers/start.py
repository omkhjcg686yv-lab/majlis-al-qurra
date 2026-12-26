"""أوامر البداية والقائمة الرئيسية."""
from __future__ import annotations

from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, FSInputFile, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.common import group_view, main_menu
from bot.services import ads_service, points_service
from bot.services.stats_service import record_event

router = Router(name="start")

BOT_LOGO = Path(__file__).resolve().parents[2] / "assets" / "bot_logo.jpg"

WELCOME_TEXT = (
    "🕌 <b>مجلس القراء | Majlis Al-Qurra</b>\n"
    "<i>رفيقك في القرآن والذكر والعلم</i>\n\n"
    "مرحبًا بك {name} 👋\n"
    "اختر من القائمة، وكل شاشة فيها الرجوع والرئيسية في نفس المكان:\n"
    "📖 القرآن والتلاوات • 🕌 محافل القراء • 📜 الحديث • 🌙 الأذكار والورد\n"
    "🕋 الصلاة والحرم • 🎓 المكتبة والأدوات • ❤️ المفضلة • ⚙️ حسابي"
)


async def menu_view(session: AsyncSession, db_user):
    """نص القائمة الرئيسية ولوحتها، مع سطر رعاية واحد إن كان مسموحًا.

    الرعاية تُعرض هنا فقط: لا تُدفع كرسالة، ولا تدخل أي شاشة محتوى ديني.
    """
    text = WELCOME_TEXT.format(name=_name(db_user))
    markup = main_menu(db_user.id)
    ad = await ads_service.pick_ad(session, db_user.id)
    if ad is None:
        return text, markup
    await ads_service.record_impression(session, ad, db_user.id)
    return text + "\n\n" + ads_service.ad_line(ad), ads_service.with_ad_button(markup, ad)


def _name(message_or_user) -> str:
    name = getattr(message_or_user, "first_name", None) or "صديقي"
    return name


@router.message(CommandStart())
async def cmd_start(message: Message, session: AsyncSession, db_user, state) -> None:
    await state.clear()
    await record_event(session, db_user.id, "start")
    payload = ""
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) > 1:
        payload = parts[1].strip()
    if payload.startswith("ref_"):
        try:
            inviter_id = int(payload[4:])
        except ValueError:
            inviter_id = 0
        if inviter_id:
            credited = await points_service.credit_referral(session, inviter_id, db_user)
            if credited:
                await message.answer(
                    "🎁 دخلت من رابط صديق، فشكرًا له. أول ملف بحث لك مجاني."
                )
    text = WELCOME_TEXT.format(name=_name(message.from_user))
    if BOT_LOGO.exists():
        try:
            await message.answer_photo(
                FSInputFile(BOT_LOGO),
                caption="🕌 <b>مجلس القراء | Majlis Al-Qurra</b>\n<i>رفيقك في القرآن والذكر والعلم</i>",
            )
        except Exception:  # noqa: BLE001
            pass
    text, markup = await menu_view(session, db_user)
    await message.answer(text, reply_markup=markup)


@router.message(CommandStart(deep_link=True))
async def cmd_start_ref(message: Message, session: AsyncSession, db_user, state) -> None:
    "/start مع رابط دعوة: ref_<user_id>"
    await cmd_start(message, session, db_user, state)


@router.message(Command("menu"))
async def cmd_menu(message: Message, session: AsyncSession, db_user, state) -> None:
    await state.clear()
    text, markup = await menu_view(session, db_user)
    await message.answer(text, reply_markup=markup)


@router.message(Command("help"))
async def cmd_help(message: Message, db_user) -> None:
    await message.answer(
        "🆘 <b>المساعدة</b>\n\n"
        "استخدم الأزرار للتنقل بين الأقسام، وفي أي قسم يوجد زر «رجوع» وزر «الرئيسية».\n"
        "الأوامر المتاحة:\n"
        "/start — القائمة الرئيسية\n"
        "/menu — القائمة الرئيسية\n"
        "/ai — المساعد الذكي\n"
        "/cancel — إلغاء أي عملية جارية\n"
        "/help — هذه الرسالة"
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, session: AsyncSession, db_user, state) -> None:
    await state.clear()
    text, markup = await menu_view(session, db_user)
    await message.answer("تم الإلغاء. اختر من القائمة:\n\n" + text, reply_markup=markup)


@router.callback_query(F.data == "menu:main")
async def cb_main_menu(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    text, markup = await menu_view(session, db_user)
    try:
        await callback.message.edit_text(text, reply_markup=markup)
    except Exception:  # الرسالة قديمة أو غير قابلة للتعديل
        await callback.message.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("m:group:"))
async def cb_menu_group(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    """شاشة مجموعة من القائمة: أعضاؤها، وأثر تنقل، ورجوع وبيت في موضعهما."""
    await callback.answer()
    key = callback.data.split(":", 2)[2]
    view = group_view(key, db_user.id)
    if view is None:
        text, markup = await menu_view(session, db_user)
    else:
        text, markup = view
    try:
        await callback.message.edit_text(text, reply_markup=markup)
    except Exception:  # الرسالة قديمة أو غير قابلة للتعديل
        await callback.message.answer(text, reply_markup=markup)


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(F.data == "go:menu")
async def cb_go_menu(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await cb_main_menu(callback, session, db_user)
