"""لوحة المالك: الإشعارات والحملات الجماعية."""
from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Broadcast
from bot.handlers.admin.common import guard
from bot.security.audit import log_admin_action

router = Router(name="admin_notify")

AUDIENCES: dict[str, str] = {
    "all": "جميع المستخدمين (غير المحظورين)",
    "active7": "النشطون خلال 7 أيام",
    "new7": "المسجلون خلال 7 أيام",
    "inactive30": "غير النشطين 30 يومًا (لإعادة التنشيط)",
}


class NotifyStates(StatesGroup):
    text = State()
    media = State()


@router.callback_query(F.data == "adm:notify")
async def admin_notify(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "notifications.send"):
        return
    await callback.answer()
    pending = (
        await session.execute(select(Broadcast).where(Broadcast.status == "pending"))
    ).scalars().all()
    kb = InlineKeyboardBuilder()
    kb.button(text="📢 حملة إشعار جديدة", callback_data="adm:notify:new")
    kb.button(text="📋 آخر الحملات", callback_data="adm:notify:list")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="🔙 لوحة المالك", callback_data="adm:home"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text(
        "📢 <b>إدارة الإشعارات</b>\n\n"
        f"حملات قيد الإرسال حاليًا: {len(pending)}\n\n"
        "يمكنك إرسال إشعار جماعي أو فردي، مع صورة أو فيديو، لمجموعة محددة من المستخدمين. "
        "الإرسال يتم في الخلفية عبر عامل الإرسال دون إبطاء البوت.",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "adm:notify:new")
async def admin_notify_new(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "notifications.send"):
        return
    await callback.answer()
    await state.set_state(NotifyStates.text)
    await callback.message.edit_text(
        "📢 <b>حملة جديدة</b>\n1/3 — اكتب نص الإشعار:",
        reply_markup=InlineKeyboardBuilder().row(
            InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:notify")
        ).as_markup(),
    )


@router.message(NotifyStates.text, F.text)
async def admin_notify_text(message: Message, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(message, session, "notifications.send"):
        return
    text_msg = message.text.strip()
    if len(text_msg) < 2:
        await message.answer("اكتب نصًا أوضح.")
        return
    if len(text_msg) > 3000:
        await message.answer("النص طويل جدًا (الحد 3000 حرف).")
        return
    await state.update_data(text=text_msg)
    await state.set_state(NotifyStates.media)
    await message.answer(
        "2/3 — أرسل رابط صورة أو فيديو للإشعار (jpg/png أو mp4)، أو أرسل «-» لنص فقط:"
    )


@router.message(NotifyStates.media, F.text)
async def admin_notify_media(message: Message, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(message, session, "notifications.send"):
        return
    media = message.text.strip()
    if media != "-" and not media.startswith(("http://", "https://")):
        await message.answer("أرسل رابطًا صحيحًا أو «-».")
        return
    if media == "-":
        media = ""
    await state.update_data(media_url=media)
    kb = InlineKeyboardBuilder()
    for key, label in AUDIENCES.items():
        kb.button(text=label, callback_data=f"adm:notify:aud:{key}")
    kb.adjust(1)
    await message.answer("3/3 — اختر الجمهور المستهدف:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:notify:aud:"))
async def admin_notify_audience(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "notifications.send"):
        return
    audience = callback.data.split(":")[3]
    if audience not in AUDIENCES:
        await callback.answer("جمهور غير معروف.", show_alert=True)
        return
    data = await state.get_data()
    if "text" not in data:
        await callback.answer("انتهت الجلسة. ابدأ حملة جديدة.", show_alert=True)
        return
    await callback.answer()
    await state.update_data(audience=audience)
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="✅ تأكيد وإرسال", callback_data=f"adm:notify:confirm:{audience}"),
        InlineKeyboardButton(text="↩️ إلغاء", callback_data="adm:notify"),
    )
    preview = html.escape(data["text"][:500])
    media = f"\n🖼️ المرفق: {html.escape(data['media_url'])}" if data.get("media_url") else ""
    await callback.message.edit_text(
        f"📢 <b>مراجعة الحملة</b>\n\nالجمهور: {AUDIENCES[audience]}{media}\n\n"
        f"<b>النص:</b>\n{preview}",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:notify:confirm:"))
async def admin_notify_confirm(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "notifications.send"):
        return
    audience = callback.data.split(":")[3]
    data = await state.get_data()
    if audience not in AUDIENCES or "text" not in data:
        await callback.answer("انتهت الجلسة. ابدأ حملة جديدة.", show_alert=True)
        return
    await state.clear()
    bc = Broadcast(
        admin_id=callback.from_user.id,
        content_type="media" if data.get("media_url") else "text",
        text=data["text"],
        media_url=data.get("media_url") or None,
        audience=audience,
        status="pending",
    )
    session.add(bc)
    await session.flush()
    await log_admin_action(session, callback.from_user.id, "broadcast_create", target_id=bc.id,
                           details={"audience": audience})
    await callback.answer("✅ أُدخلت الحملة في قائمة الإرسال.")
    await callback.message.edit_text(
        f"✅ <b>أُرسلت الحملة للمعالجة</b>\nرقم الحملة: <code>{bc.id}</code>\n"
        "سيبدأ الإرسال في الخلفية خلال ثوانٍ. تابع النتيجة من «آخر الحملات».",
        reply_markup=InlineKeyboardBuilder().row(
            InlineKeyboardButton(text="📋 الحملات", callback_data="adm:notify:list"),
            InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:notify"),
        ).as_markup(),
    )


@router.callback_query(F.data == "adm:notify:list")
async def admin_notify_list(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "notifications.send"):
        return
    await callback.answer()
    rows = (
        await session.execute(select(Broadcast).order_by(Broadcast.id.desc()).limit(10))
    ).scalars().all()
    lines = ["📋 <b>آخر الحملات</b>\n"]
    if not rows:
        lines.append("لا توجد حملات بعد.")
    for b in rows:
        status = {"pending": "⏳ قيد الانتظار", "sending": "📤 قيد الإرسال", "done": "✅ مكتملة", "failed": "❌ فشلت"}.get(b.status, b.status)
        lines.append(
            f"• #{b.id} — {status} — أُرسل {b.sent} / فشل {b.failed} من {b.total}\n"
            f"  {html.escape((b.text or '')[:60])}"
        )
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:notify"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())
