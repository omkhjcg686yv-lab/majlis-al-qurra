"""المساعد الإسلامي الذكي «رفيق مجلس القراء»."""
from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.ai.assistant import (
    AIDisabledError,
    AIError,
    AILimitError,
    ask,
    get_ai_settings,
    reset_conversation,
)
from bot.config.settings import get_settings
from bot.database.models import AIConversation, AIMessage
from bot.keyboards.common import back_home, nav_kb
from bot.services.actions_service import execute_action, parse_direct_action
from bot.services.stats_service import record_event

router = Router(name="assistant")


class AIStates(StatesGroup):
    chat = State()


def _intro_text() -> str:
    return (
        "🤖 <b>رفيق مجلس القراء</b> — المساعد الإسلامي الذكي\n\n"
        "اسألني عن القرآن وتفسيره، أو عن معاني الكلمات، أو اشرح لي حديثًا، "
        "أو اختبرني في الحفظ، أو استشرني في ورد يومي يناسبك.\n\n"
        "⚠️ أنا مساعد ذكاء اصطناعي ولستُ إنسانًا، ولا أُصدر فتاوى جازمة في المسائل الخلافية — "
        "وفي المسائل المعقدة أُحيلك إلى أهل العلم.\n\n"
        "⚡ وأستطيع التنفيذ أيضًا: قل لي مثلًا «هات سورة النساء بصوت الحصري» "
        "أو «أرسل لي آية الكرسي مع تفسيرها» أو «ابحث لي عن حديث عن الصلاة» "
        "أو «أرسل ذكرًا من أذكار الصباح» وسأنفذها فورًا.\n\n"
        "🎓 وللطلاب: اكتب «عايز امتحان فيزياء على الفصل الأول» وهيبعتلك البوت امتحانًا "
        "مناسبًا من مكتبة الامتحانات — امتحان واحد لكل مادة.\n\n"
        "اكتب سؤالك أو طلبك الآن — أو أرسل أي رسالة مباشرة إلى البوت، "
        "ويُفضَّل بدء محادثة جديدة لكل موضوع."
    )


@router.message(Command("ai"))
async def cmd_ai(message: Message, state: FSMContext, session: AsyncSession, db_user) -> None:
    await state.set_state(AIStates.chat)
    kb = InlineKeyboardBuilder()
    kb.button(text="🆕 محادثة جديدة", callback_data="ai:new")
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    kb.adjust(2)
    await message.answer(_intro_text(), reply_markup=kb.as_markup())


@router.callback_query(F.data == "m:assistant")
async def assistant_home(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "assistant")
    settings = get_settings()
    ai_settings = await get_ai_settings(session)
    kb = InlineKeyboardBuilder()
    if not ai_settings.get("enabled", True) or not settings.openai_api_key:
        text = (
            "🤖 <b>رفيق مجلس القراء</b>\n\n"
            "المساعد الذكي جاهز من ناحية الكود، لكنه يحتاج إلى مفتاح خدمة الذكاء الاصطناعي "
            "(<code>OPENAI_API_KEY</code>) ليبدأ العمل. اطلب من مالك البوت إضافته في متغيرات البيئة."
        )
        kb.row(*nav_kb("menu:main"))
        await callback.message.edit_text(text, reply_markup=kb.as_markup())
        return
    await state.set_state(AIStates.chat)
    kb.button(text="🆕 محادثة جديدة", callback_data="ai:new")
    kb.button(text="🗑️ حذف المحادثة الحالية", callback_data="ai:clear")
    kb.button(text="📂 سجل المحادثات", callback_data="ai:history")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(_intro_text(), reply_markup=kb.as_markup())


@router.callback_query(F.data == "ai:new")
async def assistant_new(callback: CallbackQuery, session: AsyncSession, db_user, state: FSMContext) -> None:
    await reset_conversation(session, db_user.id)
    await state.set_state(AIStates.chat)
    await callback.answer("بدأنا محادثة جديدة ✨")
    kb = InlineKeyboardBuilder()
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    await callback.message.answer("🆕 محادثة جديدة. اكتب سؤالك:", reply_markup=kb.as_markup())


@router.callback_query(F.data == "ai:clear")
async def assistant_clear(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await reset_conversation(session, db_user.id)
    await callback.answer("حُذفت المحادثة الحالية وبدأت محادثة جديدة.", show_alert=False)


@router.callback_query(F.data == "ai:history")
async def assistant_history(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    rows = (
        await session.execute(
            select(AIConversation)
            .where(AIConversation.user_id == db_user.id)
            .order_by(AIConversation.updated_at.desc()).limit(10)
        )
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    if not rows:
        text = "📂 لا يوجد سجل محادثات بعد."
    else:
        lines = ["📂 <b>سجل المحادثات</b>\n"]
        for c in rows[:10]:
            msgs = len((await session.execute(select(AIMessage).where(AIMessage.conversation_id == c.id))).scalars().all())
            lines.append(f"• {html.escape(c.title)} — {msgs} رسالة")
        text = "\n".join(lines)
    kb.row(*nav_kb("menu:main"))
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


async def _handle_ai_turn(message: Message, session: AsyncSession, db_user, text: str) -> None:
    if len(text) > 3000:
        await message.answer("الرسالة طويلة جدًا. اختصرها قليلًا من فضلك.")
        return
    # طلب مباشر واضح (مثل: «هات سورة النساء بصوت الحصري») يُنفَّذ فورًا
    direct = parse_direct_action(text)
    if direct is not None:
        result = await execute_action(direct["name"], direct["args"], session, db_user, message)
        if result.get("ok"):
            await record_event(session, db_user.id, "ai_message")
            return
        await message.answer(f"⚠️ {html.escape(result.get('message') or 'تعذّر تنفيذ الطلب.')}")
        return
    await message.bot.send_chat_action(message.chat.id, "typing")
    try:
        answer, _ = await ask(
            session,
            db_user.id,
            text,
            tool_executor=lambda name, args: execute_action(name, args, session, db_user, message),
        )
    except AIDisabledError as exc:
        await message.answer(f"⚠️ {exc}", reply_markup=back_home("menu:main"))
        return
    except AILimitError as exc:
        await message.answer(f"⏳ {exc}")
        return
    except AIError as exc:
        await message.answer(f"⚠️ {exc}")
        return
    await record_event(session, db_user.id, "ai_message")
    kb = InlineKeyboardBuilder()
    kb.button(text="🆕 محادثة جديدة", callback_data="ai:new")
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    kb.adjust(2)
    # تقسيم الردود الطويلة احتياطًا
    chunk_size = 3800
    parts = [answer[i:i + chunk_size] for i in range(0, len(answer), chunk_size)]
    for i, part in enumerate(parts):
        markup = kb.as_markup() if i == len(parts) - 1 else None
        await message.answer(html.escape(part), reply_markup=markup)


@router.message(AIStates.chat, F.text, F.chat.type == "private")
async def assistant_chat(message: Message, session: AsyncSession, db_user, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if not text:
        return
    await _handle_ai_turn(message, session, db_user, text)


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"), F.chat.type == "private")
async def assistant_any_text(message: Message, session: AsyncSession, db_user) -> None:
    """أي رسالة نصية حرة في البوت تُوجَّه إلى المساعد الذكي."""
    text = (message.text or "").strip()
    if not text:
        return
    await _handle_ai_turn(message, session, db_user, text)
