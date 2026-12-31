"""معالجات عامة: الأزرار غير المعروفة والنصوص غير المفهومة."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

router = Router(name="fallback")


@router.callback_query()
async def unknown_callback(callback: CallbackQuery) -> None:
    await callback.answer("هذا الإجراء غير متاح حاليًا أو انتهت صلاحيته.", show_alert=False)


@router.message(F.chat.type == "private")
async def unknown_message(message: Message) -> None:
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await message.answer(
        "لم أفهم طلبك. استخدم القائمة للتنقّل بين أقسام مجلس القراء، "
        "أو أرسل /menu لفتح الرئيسية، و/ai لبدء محادثة مع المساعد الذكي.",
        reply_markup=kb.as_markup(),
    )
