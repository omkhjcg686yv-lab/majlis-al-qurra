"""لوحة المالك: الرئيسية، الإحصائيات، إدارة الذكاء الاصطناعي، النظام."""
from __future__ import annotations

import html
import json
import os
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from bot.ai.assistant import get_ai_settings
from bot.config.settings import get_settings
from bot.database.models import AIUsage, AppSetting, AuditLog, User, UserEvent
from bot.handlers.admin.common import guard
from bot.keyboards.admin import admin_home
from bot.security.audit import log_admin_action
from bot.security.permissions import ROLE_TITLES
from bot.services import stats_service
from bot.services.db_backup import create_archive, create_backup

router = Router(name="admin_panel")


class AIAdminStates(StatesGroup):
    model = State()
    limit = State()
    prompt = State()


def _admin_menu_kb() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text="🏠 لوحة المالك", callback_data="adm:home")
    kb.button(text="🔄 تحديث", callback_data="adm:home")
    kb.adjust(2)
    return kb


@router.callback_query(F.data == "adm:home")
async def admin_home_handler(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "stats.view"):
        return
    await callback.answer()
    await log_admin_action(session, callback.from_user.id, "open_admin_panel")
    text_msg = (
        "👑 <b>لوحة المالك — مجلس القراء</b>\n\n"
        "اختر القسم الذي تريد إدارته. جميع إجراءات المشرفين تُسجَّل في سجل التدقيق."
    )
    await callback.message.edit_text(text_msg, reply_markup=admin_home())


# ---------------------------------------------------------------- stats ----

@router.callback_query(F.data == "adm:stats")
async def admin_stats(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "stats.view"):
        return
    await callback.answer()
    counts = await stats_service.count_users(session)
    events = await stats_service.events_summary(session, days=7)
    extra = await stats_service.extra_counts(session)
    # إحصاءات إضافية: الرسائل والاستماع
    listens = (
        await session.execute(
            select(func.count(UserEvent.id)).where(UserEvent.event.in_(["listen", "mushaf_read"]))
        )
    ).scalar_one()
    ai_msgs = (
        await session.execute(select(func.count(UserEvent.id)).where(UserEvent.event == "ai_message"))
    ).scalar_one()
    lines = [
        "📊 <b>إحصائيات مجلس القراء</b>\n",
        f"👥 إجمالي المستخدمين: <b>{counts['total']}</b>",
        f"🆕 مستخدمون اليوم: {counts['new_today']} · هذا الأسبوع: {counts['new_week']}",
        f"🟢 نشطون آخر 24 ساعة: {counts['active_24h']} · آخر 7 أيام: {counts['active_7d']}",
        f"😴 غير نشطين 30 يومًا: {counts['inactive_30d']}",
        f"🚫 المحظورون: {counts['banned']}",
        f"📨 الأحداث (7 أيام): {events['total_events']} · مستخدمون نشطون: {events['active_users']}",
        f"🎧 تلاوات وختمات مسجلة: {listens}",
        f"🤖 رسائل المساعد الذكي: {ai_msgs}",
        f"❤️ المفضلة: {extra['favorites']} · 📿 الختمات: {extra['khatmas']} (نشطة {extra['active_khatmas']})",
        f"📿 إجمالي عدّادات التسبيح: {extra['tasbih_total']}",
    ]
    if events["top_sections"]:
        lines.append("\n<b>أكثر الأقسام فتحًا (7 أيام)</b>")
        for key, cnt in events["top_sections"][:8]:
            lines.append(f"• {html.escape(str(key))}: {cnt}")
    if events["top_reciters"]:
        lines.append("\n<b>أكثر القراء استماعًا (7 أيام)</b>")
        for name, cnt in events["top_reciters"][:5]:
            lines.append(f"• {html.escape(str(name))}: {cnt}")
    kb = _admin_menu_kb()
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


# ------------------------------------------------------------------- AI ----

@router.callback_query(F.data == "adm:ai")
async def admin_ai(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "ai.manage"):
        return
    await callback.answer()
    settings = get_settings()
    ai = await get_ai_settings(session)
    usage = (
        await session.execute(
            select(
                func.coalesce(func.sum(AIUsage.messages), 0),
                func.coalesce(func.sum(AIUsage.prompt_tokens), 0),
                func.coalesce(func.sum(AIUsage.completion_tokens), 0),
            )
        )
    ).one()
    total_msgs, prompt_tokens, completion_tokens = usage
    lines = [
        "🤖 <b>إدارة المساعد الذكي</b>\n",
        f"الحالة: {'✅ مفعّل' if ai.get('enabled', True) else '⛔ معطّل'}",
        f"مفتاح OpenAI: {'✅ موجود في متغيرات البيئة' if settings.openai_api_key else '⚠️ غير مضبوط (OPENAI_API_KEY)'}",
        f"الموديل: <code>{html.escape(str(ai.get('model')))}</code>",
        f"الحد اليومي لكل مستخدم: {ai.get('daily_limit')} رسالة",
        f"إجمالي الرسائل: {int(total_msgs)}",
        f"توكنات الإدخال: {int(prompt_tokens):,} · الإخراج: {int(completion_tokens):,}",
        "\n💡 تكلفة الاستخدام تُحتسب حسب أسعار OpenAI المعلنة لحسابك؛ يمكنك متابعة الفاتورة من لوحة حسابك في OpenAI.",
    ]
    kb = InlineKeyboardBuilder()
    kb.button(text="⛔ تعطيل" if ai.get("enabled", True) else "✅ تفعيل", callback_data="adm:ai:toggle")
    kb.button(text="🧠 تغيير الموديل", callback_data="adm:ai:model")
    kb.button(text="🔢 الحد اليومي", callback_data="adm:ai:limit")
    kb.button(text="📝 تعديل التعليمات", callback_data="adm:ai:prompt")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 لوحة المالك", callback_data="adm:home"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


async def _set_ai_setting(session: AsyncSession, key: str, value) -> None:
    row = await session.get(AppSetting, "ai")
    data = dict(row.value) if row and isinstance(row.value, dict) else {}
    data[key] = value
    if row is None:
        session.add(AppSetting(key="ai", value=data))
    else:
        row.value = data


@router.callback_query(F.data == "adm:ai:toggle")
async def admin_ai_toggle(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "ai.manage"):
        return
    ai = await get_ai_settings(session)
    new_val = not ai.get("enabled", True)
    await _set_ai_setting(session, "enabled", new_val)
    await log_admin_action(session, callback.from_user.id, "ai_toggle", details={"enabled": new_val})
    await callback.answer("تم التبديل.")
    await admin_ai(callback, session)


@router.callback_query(F.data == "adm:ai:model")
async def admin_ai_model_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "ai.manage"):
        return
    await callback.answer()
    await state.set_state(AIAdminStates.model)
    await callback.message.edit_text(
        "🧠 أرسل اسم موديل OpenAI (مثال: <code>gpt-4o-mini</code> أو <code>gpt-4o</code>):",
        reply_markup=InlineKeyboardBuilder().row(
            InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:ai")
        ).as_markup(),
    )


@router.message(AIAdminStates.model, F.text)
async def admin_ai_model_set(message: Message, state: FSMContext, session: AsyncSession) -> None:
    model = message.text.strip()
    if not model or " " in model or len(model) > 80:
        await message.answer("اسم موديل غير صالح.")
        return
    await state.clear()
    await _set_ai_setting(session, "model", model)
    await log_admin_action(session, message.from_user.id, "ai_model", details={"model": model})
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 إدارة الذكاء", callback_data="adm:ai"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await message.answer(f"✅ الموديل الآن: <code>{html.escape(model)}</code>", reply_markup=kb.as_markup())


@router.callback_query(F.data == "adm:ai:limit")
async def admin_ai_limit_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "ai.manage"):
        return
    await callback.answer()
    await state.set_state(AIAdminStates.limit)
    await callback.message.edit_text(
        "🔢 أرسل الحد اليومي لرسائل كل مستخدم (رقم من 1 إلى 1000):",
        reply_markup=InlineKeyboardBuilder().row(
            InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:ai")
        ).as_markup(),
    )


@router.message(AIAdminStates.limit, F.text)
async def admin_ai_limit_set(message: Message, state: FSMContext, session: AsyncSession) -> None:
    raw = message.text.strip()
    if not raw.isdigit() or not (1 <= int(raw) <= 1000):
        await message.answer("أرسل رقمًا بين 1 و1000.")
        return
    await state.clear()
    await _set_ai_setting(session, "daily_limit", int(raw))
    await log_admin_action(session, message.from_user.id, "ai_limit", details={"limit": int(raw)})
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 إدارة الذكاء", callback_data="adm:ai"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await message.answer(f"✅ الحد اليومي: {raw} رسالة.", reply_markup=kb.as_markup())


@router.callback_query(F.data == "adm:ai:prompt")
async def admin_ai_prompt_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "ai.manage"):
        return
    await callback.answer()
    await state.set_state(AIAdminStates.prompt)
    await callback.message.edit_text(
        "📝 أرسل التعليمات الجديدة للمساعد (أو «افتراضي» لاستعادة الافتراضية):\n"
        "⚠️ لا يمكن للمساعد الإجابة بلا قيود شرعية؛ حافظ على قواعد عدم اختلاق الآيات والأحاديث.",
        reply_markup=InlineKeyboardBuilder().row(
            InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:ai")
        ).as_markup(),
    )


@router.message(AIAdminStates.prompt, F.text)
async def admin_ai_prompt_set(message: Message, state: FSMContext, session: AsyncSession) -> None:
    from bot.ai.assistant import SYSTEM_PROMPT
    prompt = message.text.strip()
    if not prompt:
        return
    await state.clear()
    if prompt == "افتراضي":
        await _set_ai_setting(session, "system_prompt", SYSTEM_PROMPT)
    else:
        await _set_ai_setting(session, "system_prompt", prompt[:6000])
    await log_admin_action(session, message.from_user.id, "ai_prompt_update")
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 إدارة الذكاء", callback_data="adm:ai"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await message.answer("✅ حُدّثت تعليمات المساعد.", reply_markup=kb.as_markup())


# --------------------------------------------------------------- system ----

@router.callback_query(F.data == "adm:system")
async def admin_system(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "system.view"):
        return
    await callback.answer()
    settings = get_settings()
    db_ok = True
    try:
        await session.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    total_users = (await session.execute(select(func.count(User.id)))).scalar_one()
    last_audit = (
        await session.execute(select(func.count(AuditLog.id)))
    ).scalar_one()
    lines = [
        "⚙️ <b>إدارة النظام</b>\n",
        f"قاعدة البيانات: {'✅ متصلة' if db_ok else '❌ خطأ' } — النوع: {'PostgreSQL' if settings.is_postgres else 'SQLite'}",
        f"المستخدمون: {total_users}",
        f"سجلات التدقيق: {last_audit}",
        f"Webhook: {'✅ مفعّل' if settings.webhook_enabled else '⏸️ غير مفعّل (Polling)'}",
        "الخدمات الداخلية: مهمة الإشعارات المجدولة تعمل في الخلفية داخل البوت.",
        f"حد الطلبات لكل مستخدم: {settings.rate_limit_per_minute} / دقيقة",
    ]
    kb = InlineKeyboardBuilder()
    kb.button(text="💾 إنشاء نسخة احتياطية", callback_data="adm:system:backup")
    kb.button(text="📋 آخر سجلات التدقيق", callback_data="adm:system:audit")
    kb.button(text="🧪 فحص الاتصال", callback_data="adm:system:ping")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 لوحة المالك", callback_data="adm:home"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data == "adm:system:ping")
async def admin_system_ping(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "system.view"):
        return
    await session.execute(text("SELECT 1"))
    await callback.answer("✅ قاعدة البيانات تستجيب.", show_alert=True)


@router.callback_query(F.data == "adm:system:backup")
async def admin_system_backup(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "system.view"):
        return
    settings = get_settings()
    if settings.owner_id and callback.from_user.id != settings.owner_id:
        await callback.answer("النسخة الكاملة متاحة للمالك فقط.", show_alert=True)
        return
    try:
        path = await create_archive(session)
        await log_admin_action(session, callback.from_user.id, "db_backup", details={"path": path})
        size_kb = max(1, os.path.getsize(path) // 1024)
        await callback.message.answer_document(
            FSInputFile(path, filename=os.path.basename(path)),
            caption=(
                "💾 <b>نسخة بيانات البوت</b>\n"
                f"{os.path.basename(path)} — {size_kb} كيلوبايت\n"
                "قاعدة البيانات + نتايج الامتحانات."
            ),
        )
        await callback.answer("✅ تم إنشاء النسخة وإرسالها هنا.", show_alert=True)
    except Exception as exc:
        await callback.answer(f"⚠️ تعذّر إنشاء النسخة: {exc}", show_alert=True)


@router.callback_query(F.data == "adm:system:audit")
async def admin_system_audit(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "system.view"):
        return
    await callback.answer()
    rows = (
        await session.execute(select(AuditLog).order_by(AuditLog.id.desc()).limit(15))
    ).scalars().all()
    lines = ["📋 <b>آخر إجراءات المشرفين</b>\n"]
    if not rows:
        lines.append("لا توجد سجلات بعد.")
    for r in rows:
        ts = r.created_at.strftime("%m-%d %H:%M") if r.created_at else ""
        lines.append(f"• {ts} — <code>{r.actor_id}</code>: {html.escape(r.action)}"
                     + (f" → {r.target_id}" if r.target_id else ""))
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:system"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())
