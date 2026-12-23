"""أوامر البداية والقائمة الرئيسية."""
from __future__ import annotations

from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, FSInputFile, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.common import main_menu
from bot.services.stats_service import record_event

router = Router(name="start")

BOT_LOGO = Path(__file__).resolve().parents[2] / "assets" / "bot_logo.jpg"

WELCOME_TEXT = (
    "🕌 <b>مجلس القراء | Majlis Al-Qurra</b>\n"
    "<i>رفيقك في القرآن والذكر والعلم</i>\n\n"
    "مرحبًا بك {name} 👋\n"
    "اختر القسم الذي تريده من القائمة:\n"
    "📖 القرآن الكريم • 📚 المصحف • 📻 الإذاعة • 🌙 الأذكار • 📜 الحديث • 🕋 الحرم المكي\n"
    "🤖 المساعد الذكي • 🕌 مواقيت الصلاة • 📿 المسبحة • 🎓 المكتبة • 👥 المجتمع"
)


def _name(message_or_user) -> str:
    name = getattr(message_or_user, "first_name", None) or "صديقي"
    return name


@router.message(CommandStart())
async def cmd_start(message: Message, session: AsyncSession, db_user, state) -> None:
    await state.clear()
    await record_event(session, db_user.id, "start")
    text = WELCOME_TEXT.format(name=_name(message.from_user))
    if BOT_LOGO.exists():
        try:
            await message.answer_photo(
                FSInputFile(BOT_LOGO),
                caption="🕌 <b>مجلس القراء | Majlis Al-Qurra</b>\n<i>رفيقك في القرآن والذكر والعلم</i>",
            )
        except Exception:  # noqa: BLE001
            pass
    await message.answer(text, reply_markup=main_menu(db_user.id))


@router.message(Command("menu"))
async def cmd_menu(message: Message, db_user, state) -> None:
    await state.clear()
    await message.answer("🏠 القائمة الرئيسية:", reply_markup=main_menu(db_user.id))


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
async def cmd_cancel(message: Message, state) -> None:
    await state.clear()
    await message.answer("تم الإلغاء. اختر من القائمة:", reply_markup=main_menu(message.from_user.id))


@router.callback_query(F.data == "menu:main")
async def cb_main_menu(callback: CallbackQuery, db_user) -> None:
    await callback.answer()
    text = WELCOME_TEXT.format(name=_name(callback.from_user))
    try:
        await callback.message.edit_text(text, reply_markup=main_menu(db_user.id))
    except Exception:  # الرسالة قديمة أو غير قابلة للتعديل
        await callback.message.answer(text, reply_markup=main_menu(db_user.id))


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(F.data == "go:menu")
async def cb_go_menu(callback: CallbackQuery, db_user) -> None:
    await cb_main_menu(callback, db_user)
