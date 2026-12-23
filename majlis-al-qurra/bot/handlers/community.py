"""مجتمع القراء: مجموعات الحفظ والمراجعة والختمات والنقاش."""
from __future__ import annotations

import html
import math

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, ChatMemberUpdated, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import CommunityGroup, GroupMember, Report
from bot.keyboards.common import back_home, nav_kb
from bot.services.stats_service import record_event

router = Router(name="community")

KIND_TITLES: dict[str, str] = {
    "hifz": "📖 حفظ القرآن",
    "revision": "🔄 مراجعة الحفظ",
    "khatma": "📿 ختمة جماعية",
    "discussion": "💬 نقاش وتدبر",
}
PAGE_SIZE = 6


class CommunityStates(StatesGroup):
    create_name = State()
    create_kind = State()
    create_desc = State()
    report_text = State()


@router.callback_query(F.data == "m:community")
async def community_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "community")
    memberships = (
        await session.execute(select(func.count(GroupMember.id)).where(GroupMember.user_id == db_user.id))
    ).scalar_one()
    groups_total = (
        await session.execute(select(func.count(CommunityGroup.id)).where(CommunityGroup.is_active.is_(True)))
    ).scalar_one()
    kb = InlineKeyboardBuilder()
    kb.button(text=f"👥 مجموعاتي ({memberships})", callback_data="cm:mine:0")
    kb.button(text=f"🧭 استكشاف المجموعات ({groups_total})", callback_data="cm:all:0")
    kb.button(text="➕ إنشاء مجموعة", callback_data="cm:create")
    kb.button(text="🔗 ربط مجموعة تيليجرام", callback_data="cm:link_info")
    kb.button(text="🚩 الإبلاغ عن مخالفة", callback_data="cm:report")
    kb.adjust(1)
    kb.row(*nav_kb("menu:main"))
    await callback.message.edit_text(
        "👥 <b>مجتمع القراء</b>\n\n"
        "مجموعات للحفظ والمراجعة والختمات والنقاش الهادف. "
        "اختر ما تريد:",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "cm:mine:0")
async def community_mine(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    rows = (
        await session.execute(
            select(CommunityGroup, GroupMember.role)
            .join(GroupMember, GroupMember.group_id == CommunityGroup.id)
            .where(GroupMember.user_id == db_user.id, CommunityGroup.is_active.is_(True))
            .order_by(CommunityGroup.id)
        )
    ).all()
    kb = InlineKeyboardBuilder()
    if not rows:
        text = "👥 لم تنضم إلى أي مجموعة بعد. استكشف المجموعات أو أنشئ مجموعتك."
    else:
        text = "👥 <b>مجموعاتي</b>\nاختر مجموعة:"
        for group, role in rows:
            role_label = " (مشرف)" if role in ("owner", "moderator") else ""
            kb.button(text=f"{group.name}{role_label}", callback_data=f"cm:group:{group.id}:0")
        kb.adjust(1)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="m:community"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("cm:all:"))
async def community_all(callback: CallbackQuery, session: AsyncSession) -> None:
    await callback.answer()
    page = int(callback.data.split(":")[2])
    total = (
        await session.execute(select(func.count(CommunityGroup.id)).where(CommunityGroup.is_active.is_(True)))
    ).scalar_one()
    kb = InlineKeyboardBuilder()
    if total == 0:
        text = "🧭 لا توجد مجموعات عامة بعد. كن أول من ينشئ مجموعة!"
    else:
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page = max(0, min(page, pages - 1))
        groups = (
            await session.execute(
                select(CommunityGroup).where(CommunityGroup.is_active.is_(True))
                .order_by(CommunityGroup.id).offset(page * PAGE_SIZE).limit(PAGE_SIZE)
            )
        ).scalars().all()
        text = "🧭 <b>المجموعات المتاحة</b>\nاختر مجموعة:"
        for g in groups:
            kb.button(text=f"{KIND_TITLES.get(g.kind, '👥')}: {g.name}", callback_data=f"cm:group:{g.id}:{page}")
        kb.adjust(1)
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"cm:all:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
        if page + 1 < pages:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"cm:all:{page + 1}"))
        kb.row(*nav)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="m:community"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("cm:group:"))
async def community_group_view(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    parts = callback.data.split(":")
    group_id, page = int(parts[2]), int(parts[3])
    group = await session.get(CommunityGroup, group_id)
    if group is None or not group.is_active:
        await callback.message.edit_text("المجموعة غير متاحة.", reply_markup=back_home("m:community"))
        return
    members_count = (
        await session.execute(select(func.count(GroupMember.id)).where(GroupMember.group_id == group.id))
    ).scalar_one()
    membership = (
        await session.execute(
            select(GroupMember).where(GroupMember.group_id == group.id, GroupMember.user_id == db_user.id)
        )
    ).scalar_one_or_none()
    lines = [
        f"👥 <b>{html.escape(group.name)}</b>",
        f"النوع: {KIND_TITLES.get(group.kind, group.kind)}",
        f"الأعضاء: {members_count}",
    ]
    if group.description:
        lines.append(f"\n{html.escape(group.description)}")
    if group.telegram_chat_id:
        lines.append("\n🔗 مرتبطة بمجموعة تيليجرام.")
    kb = InlineKeyboardBuilder()
    if membership is None:
        kb.button(text="✅ انضم إلى المجموعة", callback_data=f"cm:join:{group.id}")
    else:
        role = "المشرف" if membership.role in ("owner", "moderator") else "عضو"
        lines.append(f"\nأنت: {role}")
        kb.button(text="🚪 مغادرة المجموعة", callback_data=f"cm:leave:{group.id}")
    if membership and membership.role in ("owner", "moderator"):
        kb.button(text="🚩 الإبلاغ عن مشكلة", callback_data=f"cm:report_group:{group.id}")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="m:community"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("cm:join:"))
async def community_join(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    group_id = int(callback.data.split(":")[2])
    group = await session.get(CommunityGroup, group_id)
    if group is None or not group.is_active:
        await callback.answer("المجموعة غير متاحة.", show_alert=True)
        return
    existing = (
        await session.execute(
            select(GroupMember).where(GroupMember.group_id == group_id, GroupMember.user_id == db_user.id)
        )
    ).scalar_one_or_none()
    if existing:
        await callback.answer("أنت عضو بالفعل.")
        return
    session.add(GroupMember(group_id=group_id, user_id=db_user.id, role="member"))
    await record_event(session, db_user.id, "group_join", str(group_id))
    await callback.answer("✅ انضممت إلى المجموعة.")
    await community_group_view(callback, session, db_user)


@router.callback_query(F.data.startswith("cm:leave:"))
async def community_leave(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    group_id = int(callback.data.split(":")[2])
    membership = (
        await session.execute(
            select(GroupMember).where(GroupMember.group_id == group_id, GroupMember.user_id == db_user.id)
        )
    ).scalar_one_or_none()
    if membership:
        await session.delete(membership)
        await callback.answer("غادرت المجموعة.")
    else:
        await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="m:community"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text("🚪 غادرت المجموعة.", reply_markup=kb.as_markup())


@router.callback_query(F.data == "cm:create")
async def community_create_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(CommunityStates.create_name)
    await callback.message.edit_text(
        "➕ <b>إنشاء مجموعة جديدة</b>\n\nاكتب اسم المجموعة (مثال: حفظ جزء عمّ في شهر):",
        reply_markup=back_home("m:community"),
    )


@router.message(CommunityStates.create_name, F.text)
async def community_create_name(message: Message, state: FSMContext) -> None:
    name = message.text.strip()[:80]
    if len(name) < 2:
        await message.answer("اكتب اسمًا للمجموعة.")
        return
    await state.update_data(name=name)
    await state.set_state(CommunityStates.create_kind)
    kb = InlineKeyboardBuilder()
    for key, title in KIND_TITLES.items():
        kb.button(text=title, callback_data=f"cm:kind:{key}")
    kb.adjust(1)
    await message.answer("اختر نوع المجموعة:", reply_markup=kb.as_markup())


@router.callback_query(CommunityStates.create_kind, F.data.startswith("cm:kind:"))
async def community_create_kind(callback: CallbackQuery, state: FSMContext) -> None:
    kind = callback.data.split(":")[2]
    if kind not in KIND_TITLES:
        await callback.answer("نوع غير معروف.", show_alert=True)
        return
    await callback.answer()
    await state.update_data(kind=kind)
    await state.set_state(CommunityStates.create_desc)
    await callback.message.edit_text("اكتب وصفًا مختصرًا للمجموعة (أو أرسل «-» لتخطيه):")


@router.message(CommunityStates.create_desc, F.text)
async def community_create_desc(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    desc = message.text.strip()
    if desc == "-":
        desc = ""
    data = await state.get_data()
    await state.clear()
    group = CommunityGroup(
        name=data.get("name", "مجموعة"),
        kind=data.get("kind", "hifz"),
        owner_id=db_user.id,
        description=desc[:500],
        is_active=True,
    )
    session.add(group)
    await session.flush()
    session.add(GroupMember(group_id=group.id, user_id=db_user.id, role="owner"))
    await record_event(session, db_user.id, "group_create", str(group.id))
    kb = InlineKeyboardBuilder()
    kb.button(text="👥 عرض المجموعة", callback_data=f"cm:group:{group.id}:0")
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    kb.adjust(1)
    await message.answer(f"✅ أُنشئت مجموعة «{html.escape(group.name)}» بنجاح.", reply_markup=kb.as_markup())


@router.callback_query(F.data == "cm:link_info")
async def community_link_info(callback: CallbackQuery) -> None:
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.row(*nav_kb("m:community"))
    await callback.message.edit_text(
        "🔗 <b>ربط مجموعة تيليجرام</b>\n\n"
        "لربط مجموعة تيليجرام خارجية بالبوت:\n"
        "1. أضف البوت إلى مجموعتك.\n"
        "2. ارفع رتبته إلى «مشرف» (Admin) مع صلاحيات إدارة المجموعة.\n"
        "3. سيتعرّف البوت تلقائيًا على المجموعة ويظهر رابط انضمامها هنا.\n\n"
        "⚠️ لا يطّلع البوت على أرقام الهواتف أو البيانات الخاصة، ولا يرسل رسائل "
        "إلا بإذن مشرفي المجموعة.",
        reply_markup=kb.as_markup(),
    )


@router.my_chat_member()
async def bot_added_to_group(event: ChatMemberUpdated, session: AsyncSession) -> None:
    """عند إضافة البوت مشرفًا إلى مجموعة: التسجيل والإعلان التعليمي."""
    chat = event.chat
    new_member = event.new_chat_member
    if chat.type not in ("group", "supergroup"):
        return
    if new_member.user is None or not new_member.user.is_bot:
        return
    try:
        from aiogram.types import ChatMemberAdministrator
        if isinstance(new_member, ChatMemberAdministrator):
            exists = (
                await session.execute(
                    select(CommunityGroup).where(CommunityGroup.telegram_chat_id == chat.id)
                )
            ).scalar_one_or_none()
            if exists is None:
                group = CommunityGroup(
                    name=chat.title or "مجموعة تيليجرام",
                    kind="discussion",
                    owner_id=event.from_user.id if event.from_user else 0,
                    description="مجموعة تيليجرام مرتبطة بالبوت",
                    telegram_chat_id=chat.id,
                    is_active=True,
                )
                session.add(group)
            await event.bot.send_message(
                chat.id,
                "🕌 بسم الله، أُضيف مجلس القراء إلى المجموعة.\n"
                "استخدم /menu لفتح القائمة، ويمكن للمشرفين ضبط إعدادات المجموعة من لوحة المجموعة.",
            )
    except Exception:
        pass


@router.callback_query(F.data == "cm:report")
async def community_report_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.set_state(CommunityStates.report_text)
    await callback.message.edit_text(
        "🚩 <b>الإبلاغ عن مخالفة</b>\n\n"
        "اكتب وصفًا مختصرًا للمخالفة (اسم المجموعة أو المستخدم، ونوع الإساءة). "
        "يراجع البلاغ فريق الإشراف ويُتخذ الإجراء المناسب:",
        reply_markup=back_home("m:community"),
    )


@router.callback_query(F.data.startswith("cm:report_group:"))
async def community_report_group(callback: CallbackQuery, state: FSMContext) -> None:
    group_id = int(callback.data.split(":")[2])
    await callback.answer()
    await state.update_data(group_id=group_id)
    await state.set_state(CommunityStates.report_text)
    await callback.message.edit_text(
        "🚩 اكتب وصف المشكلة أو المخالفة في هذه المجموعة:",
        reply_markup=back_home("m:community"),
    )


@router.message(CommunityStates.report_text, F.text)
async def community_report_do(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    text = message.text.strip()[:1000]
    if len(text) < 5:
        await message.answer("اكتب وصفًا أوضح للمخالفة.")
        return
    data = await state.get_data()
    await state.clear()
    session.add(Report(reporter_id=db_user.id, group_id=data.get("group_id"), reason=text))
    await record_event(session, db_user.id, "report_submit")
    await message.answer(
        "✅ وصل بلاغك إلى فريق الإشراف. شكرًا لمساهمتك في حماية المجتمع.",
        reply_markup=back_home("m:community"),
    )
