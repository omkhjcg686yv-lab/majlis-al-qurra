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
MAHAFIL_SHORTCUT = "q:mahafil:0"


MENU_GROUPS: list[dict] = [
    {
        "key": "quran",
        "title": "📖 القرآن والتلاوات",
        "items": [
            ("📖 القرآن الكريم", "m:quran"),
            ("📚 المصحف الشريف", "m:mushaf"),
            ("📻 إذاعة القرآن", "m:radio"),
        ],
    },
    # المحافل تبقى ضغطة واحدة: 2181 تسجيلًا لا تُخفى خلف قائمة
    {"key": "mahafil", "title": "🕌 محافل القراء", "direct": "q:mahafil:0"},
    {"key": "muadh", "title": "🎙️ معاذ عليان", "direct": "m:muadh"},
    {"key": "hadith", "title": "📜 الحديث الشريف", "direct": "m:hadith"},
    {
        "key": "adhkar",
        "title": "🌙 الأذكار والورد",
        "items": [
            ("🌙 الأذكار والورد اليومي", "m:adhkar"),
            ("📿 المسبحة الإلكترونية", "m:tasbih"),
        ],
    },
    {
        "key": "worship",
        "title": "🕋 الصلاة والحرم",
        "items": [
            ("🕌 مواقيت الصلاة", "m:prayer"),
            ("🕋 الحرم المكي", "m:haram"),
        ],
    },
    {
        "key": "library",
        "title": "🎓 المكتبة والأدوات",
        "items": [
            ("🎓 المكتبة الإسلامية", "m:library"),
            ("📝 ملف بحث بالنقاط", "m:research"),
            ("✨ المزيد — 44 إضافة", "m:more"),
            ("👥 مجتمع القراء", "m:community"),
        ],
    },
    {"key": "favorites", "title": "❤️ المفضلة", "direct": "m:favorites"},
    {
        "key": "account",
        "title": "⚙️ حسابي وإعداداتي",
        "items": [
            ("⚙️ حسابي وإعداداتي", "m:account"),
            ("🤖 المساعد الذكي", "m:assistant"),
        ],
    },
]

MENU_BY_KEY: dict[str, dict] = {group["key"]: group for group in MENU_GROUPS}

# سطر التنقل الموحّد: نفس الموضع في كل شاشة
BACK_TEXT = "🔙 رجوع"
HOME_TEXT = "🏠 الرئيسية"


def crumb(*parts: str) -> str:
    """أثر التنقل أعلى عنوان الشاشة: أين هو الآن ومن أين جاء."""
    return " › ".join(part for part in parts if part)


def nav_row(back: str = "menu:main") -> list[InlineKeyboardButton]:
    """صف التنقل الثابت: الرجوع ثم الرئيسية، في آخر الشاشة دائمًا."""
    return [
        InlineKeyboardButton(text=BACK_TEXT, callback_data=back),
        InlineKeyboardButton(text=HOME_TEXT, callback_data="menu:main"),
    ]


def page_row(prefix: str, page: int, pages: int) -> list[InlineKeyboardButton]:
    """صف التقليب الموحّد: الأسهم في نفس المكان وصيغة العدّاد نفسها."""
    row: list[InlineKeyboardButton] = []
    if page > 0:
        row.append(InlineKeyboardButton(text="⬅️", callback_data=f"{prefix}:{page - 1}"))
    row.append(InlineKeyboardButton(text=f"{page + 1}/{max(pages, 1)}", callback_data="noop"))
    if page + 1 < pages:
        row.append(InlineKeyboardButton(text="➡️", callback_data=f"{prefix}:{page + 1}"))
    return row


def main_menu(user_id: int) -> InlineKeyboardMarkup:
    """تسعة مداخل على الأكثر، اثنان في كل صف، ولوحة المالك وحدها آخرًا.

    القسم التاسع «معاذ عليان» أضافه المالك كمدخل مستقل، فبقي كل مدخل ظاهرًا
    بدل حشره داخل مجموعة قائمة.
    """
    kb = InlineKeyboardBuilder()
    for group in MENU_GROUPS:
        kb.button(
            text=group["title"],
            callback_data=group.get("direct") or f"m:group:{group['key']}",
        )
    kb.adjust(2)
    if is_owner(user_id):
        kb.row(InlineKeyboardButton(text="👑 لوحة المالك", callback_data="adm:home"))
    return kb.as_markup()


def group_view(key: str, user_id: int) -> tuple[str, InlineKeyboardMarkup] | None:
    """شاشة مجموعة: عنوان بأثر تنقل، أعضاؤها اثنان في صف، ثم الرجوع والرئيسية."""
    group = MENU_BY_KEY.get(key)
    if group is None:
        return None
    kb = InlineKeyboardBuilder()
    for title, data in group["items"]:
        kb.button(text=title, callback_data=data)
    kb.adjust(2)
    kb.row(*nav_row("menu:main"))
    text = f"{crumb(HOME_TEXT, group['title'])}\n\nاختر ما تريد:"
    return text, kb.as_markup()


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
