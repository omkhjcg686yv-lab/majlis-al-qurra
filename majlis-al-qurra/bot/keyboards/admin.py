"""لوحات مفاتيح لوحة المالك."""
from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


ADMIN_SECTIONS: list[tuple[str, str]] = [
    ("stats", "📊 الإحصائيات"),
    ("users", "👤 إدارة المستخدمين"),
    ("content", "📝 إدارة المحتوى"),
    ("exams", "🎓 الامتحانات"),
    ("channels", "📣 القنوات"),
    ("notify", "📢 الإشعارات"),
    ("ai", "🤖 إدارة الذكاء الاصطناعي"),
    ("admins", "🛡️ إدارة المشرفين"),
    ("revenue", "💰 الأرباح والتبرعات"),
    ("system", "⚙️ إدارة النظام"),
]


def admin_home() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, title in ADMIN_SECTIONS:
        kb.button(text=title, callback_data=f"adm:{key}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    return kb.as_markup()


def admin_back(target: str = "adm:home") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🔙 رجوع", callback_data=target)
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    kb.adjust(2)
    return kb.as_markup()


def content_menu() -> InlineKeyboardMarkup:
    items = [
        ("reciter", "🎙️ إضافة قارئ"),
        ("recitation", "🎵 إضافة تلاوة"),
        ("dhikr", "🌙 إضافة ذكر"),
        ("hadith", "📜 إضافة حديث"),
        ("book", "📚 إضافة كتاب"),
        ("haram", "🕋 إضافة فيديو الحرم"),
    ]
    kb = InlineKeyboardBuilder()
    for key, title in items:
        kb.button(text=title, callback_data=f"adm:content:{key}")
    kb.button(text="🗑️ حذف محتوى", callback_data="adm:content:delete")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:home"), InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    return kb.as_markup()
