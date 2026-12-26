"""لوحات المفاتيح المشتركة: الرئيسية، الرجوع، الصفحات."""
from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.security.permissions import is_owner

SECTIONS: list[tuple[str, str, str]] = [
    ("quran", "📖 القرآن الكريم", "m:quran"),
    ("mushaf", "📚 المصحف الشريف", "m:mushaf"),
    ("radio", "📻 إذاعة القرآن", "m:radio"),
    ("adhkar", "🌙 الأذكار والورد اليومي", "m:adhkar"),
    ("hadith", "📜 الحديث الشريف", "m:hadith"),
    ("haram", "🕋 الحرم المكي", "m:haram"),
    ("assistant", "🤖 المساعد الإسلامي", "m:assistant"),
    ("prayer", "🕌 مواقيت الصلاة", "m:prayer"),
    ("tasbih", "📿 المسبحة الإلكترونية", "m:tasbih"),
    ("library", "🎓 المكتبة الإسلامية", "m:library"),
    ("research", "📝 ملف بحث بالنقاط", "m:research"),
    ("community", "👥 مجتمع القراء", "m:community"),
    ("favorites", "❤️ المفضلة", "m:favorites"),
    ("more", "✨ المزيد", "m:more"),
    ("account", "⚙️ حسابي وإعداداتي", "m:account"),
]

SECTION_TITLES: dict[str, str] = {key: title for key, title, _ in SECTIONS}

# وجهة اختصار المحافل: قائمة أقسام المنشاوي
MAHAFIL_SHORTCUT = "q:mahafil:minshawi:0"


def main_menu(user_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for _, title, data in SECTIONS:
        kb.button(text=title, callback_data=data)
    kb.adjust(2)
    # اختصار المحافل: ضغطة واحدة بدل المرور بالقرآن الكريم
    kb.row(InlineKeyboardButton(text="🕌 محافل القراء", callback_data=MAHAFIL_SHORTCUT))
    if is_owner(user_id):
        kb.row(InlineKeyboardButton(text="👑 لوحة المالك", callback_data="adm:home"))
    return kb.as_markup()


def back_home(callback_data: str = "menu:main") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🔙 رجوع", callback_data=callback_data)
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    kb.adjust(2)
    return kb.as_markup()


def nav_kb(back: str = "menu:main") -> list[InlineKeyboardButton]:
    return [
        InlineKeyboardButton(text="🔙 رجوع", callback_data=back),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    ]


def paginate_kb(
    prefix: str,
    page: int,
    total_pages: int,
    back: str = "menu:main",
) -> InlineKeyboardMarkup:
    """أزرار التنقل بين الصفحات مع الرجوع والرئيسية."""
    kb = InlineKeyboardBuilder()
    row: list[InlineKeyboardButton] = []
    if page > 0:
        row.append(InlineKeyboardButton(text="⬅️", callback_data=f"{prefix}:{page - 1}"))
    row.append(InlineKeyboardButton(text=f"{page + 1}/{max(total_pages, 1)}", callback_data="noop"))
    if page + 1 < total_pages:
        row.append(InlineKeyboardButton(text="➡️", callback_data=f"{prefix}:{page + 1}"))
    if row:
        kb.row(*row)
    kb.row(*nav_kb(back))
    return kb.as_markup()


def confirm_kb(yes_data: str, no_data: str = "menu:main") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ نعم", callback_data=yes_data)
    kb.button(text="❌ إلغاء", callback_data=no_data)
    kb.adjust(2)
    return kb.as_markup()
