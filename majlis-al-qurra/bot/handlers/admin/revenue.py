"""لوحة المالك: الإيرادات والتبرعات والإعلانات الاختيارية."""
from __future__ import annotations

import html
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import AppSetting, RevenueRecord
from bot.handlers.admin.common import guard
from bot.security.audit import log_admin_action

router = Router(name="admin_revenue")

KINDS: dict[str, str] = {
    "donation": "تبرع اختياري",
    "sponsorship": "رعاية",
    "ads": "إعلان مناسب",
    "partnership": "شراكة تعليمية",
    "charity": "حملة خيرية موثوقة",
}


class RevenueStates(StatesGroup):
    title = State()
    amount = State()
    note = State()


async def _ads_enabled(session: AsyncSession) -> bool:
    row = await session.get(AppSetting, "ads_enabled")
    if row and isinstance(row.value, dict):
        return bool(row.value.get("enabled", False))
    return False


@router.callback_query(F.data == "adm:revenue")
async def admin_revenue(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "revenue.view"):
        return
    await callback.answer()
    totals = (
        await session.execute(
            select(RevenueRecord.kind, func.coalesce(func.sum(RevenueRecord.amount), 0), func.count(RevenueRecord.id))
            .group_by(RevenueRecord.kind)
        )
    ).all()
    rows = (
        await session.execute(select(RevenueRecord).order_by(RevenueRecord.id.desc()).limit(10))
    ).scalars().all()
    ads_on = await _ads_enabled(session)
    lines = [
        "💰 <b>الإيرادات والتبرعات</b>\n",
        "الإعلانات: " + ("✅ مفعّلة" if ads_on else "⛔ معطّلة"),
        "ℹ️ لا توجد اشتراكات إجبارية ولا محتوى مدفوع، ولا إعلانات داخل نصوص القرآن.",
    ]
    if totals:
        lines.append("\n<b>الإجمالي حسب النوع</b>")
        for kind, amount, cnt in totals:
            lines.append(f"• {KINDS.get(kind, kind)}: {float(amount):,.2f} ({cnt})")
    else:
        lines.append("\nلا توجد سجلات إيرادات بعد.")
    if rows:
        lines.append("\n<b>آخر السجلات</b>")
        for r in rows:
            when = r.occurred_at.strftime("%Y-%m-%d") if r.occurred_at else ""
            lines.append(f"• {when} — {KINDS.get(r.kind, r.kind)}: {r.amount:.2f} {r.currency} — {html.escape(r.title or '')}")
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ تسجيل إيراد/تبرع", callback_data="adm:revenue:add")
    kb.button(text="⛔ تعطيل الإعلانات" if ads_on else "✅ تفعيل الإعلانات", callback_data="adm:revenue:ads")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 لوحة المالك", callback_data="adm:home"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data == "adm:revenue:ads")
async def admin_revenue_ads(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "revenue.manage"):
        return
    new_val = not await _ads_enabled(session)
    row = await session.get(AppSetting, "ads_enabled")
    if row is None:
        session.add(AppSetting(key="ads_enabled", value={"enabled": new_val}))
    else:
        row.value = {"enabled": new_val}
    await log_admin_action(session, callback.from_user.id, "ads_toggle", details={"enabled": new_val})
    await callback.answer("تم التبديل.")
    await admin_revenue(callback, session)


@router.callback_query(F.data == "adm:revenue:add")
async def admin_revenue_add_start(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "revenue.manage"):
        return
    await callback.answer()
    await callback.message.edit_text(
        "💰 <b>تسجيل إيراد جديد</b>\n1/4 — اختر النوع:",
        reply_markup=InlineKeyboardBuilder().row(
            *[InlineKeyboardButton(text=label, callback_data=f"adm:revkind:{key}") for key, label in list(KINDS.items())[:2]]
        ).row(
            *[InlineKeyboardButton(text=label, callback_data=f"adm:revkind:{key}") for key, label in list(KINDS.items())[2:]]
        ).row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:revenue")).as_markup(),
    )


@router.callback_query(F.data.startswith("adm:revkind:"))
async def admin_revenue_kind(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "revenue.manage"):
        return
    kind = callback.data.split(":")[2]
    if kind not in KINDS:
        await callback.answer("غير معروف.", show_alert=True)
        return
    await callback.answer()
    await state.update_data(kind=kind)
    await state.set_state(RevenueStates.title)
    await callback.message.edit_text("2/4 — أرسل عنوان السجل (مثال: تبرع من فاعل خير):",
                                    reply_markup=InlineKeyboardBuilder().row(
                                        InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:revenue")
                                    ).as_markup())


@router.message(RevenueStates.title, F.text)
async def admin_revenue_title(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if "kind" not in data:
        await message.answer("اختر نوع الإيراد أولًا من الأزرار (أو ابدأ من جديد عبر /menu).")
        return
    await state.update_data(title=message.text.strip()[:200])
    await state.set_state(RevenueStates.amount)
    await message.answer("3/4 — أرسل المبلغ (رقم، بالريال السعودي افتراضيًا):")


@router.message(RevenueStates.amount, F.text)
async def admin_revenue_amount(message: Message, state: FSMContext) -> None:
    raw = message.text.strip().replace(",", "")
    try:
        amount = float(raw)
    except ValueError:
        await message.answer("أرسل مبلغًا رقميًا صحيحًا، مثال: 150 أو 99.5")
        return
    if amount < 0 or amount > 10_000_000:
        await message.answer("المبلغ غير منطقي.")
        return
    await state.update_data(amount=amount)
    await state.set_state(RevenueStates.note)
    await message.answer("4/4 — أرسل ملاحظة (أو «-»):")


@router.message(RevenueStates.note, F.text)
async def admin_revenue_note(message: Message, state: FSMContext, session: AsyncSession) -> None:
    note = message.text.strip()
    data = await state.get_data()
    await state.clear()
    rec = RevenueRecord(
        kind=data.get("kind", "donation"),
        title=data.get("title", ""),
        amount=float(data.get("amount", 0)),
        currency="SAR",
        note="" if note == "-" else note[:500],
        occurred_at=datetime.now(timezone.utc),
        created_by=message.from_user.id,
    )
    session.add(rec)
    await session.flush()
    await log_admin_action(session, message.from_user.id, "revenue_add", target_id=rec.id,
                           details={"amount": rec.amount, "kind": rec.kind})
    kb = InlineKeyboardBuilder()
    kb.button(text="💰 الإيرادات", callback_data="adm:revenue")
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    kb.adjust(2)
    await message.answer(f"✅ سُجّل الإيراد: {rec.amount:.2f} {rec.currency}.", reply_markup=kb.as_markup())
