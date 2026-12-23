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

from bot.database.models import Ad, AppSetting, RevenueRecord, User
from bot.services import ads_service, points_service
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
    ad_text = State()
    ad_url = State()
    grant_user = State()
    grant_amount = State()
    grant_reason = State()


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
    active_ads = (
        await session.execute(select(func.count(Ad.id)).where(Ad.is_active.is_(True)))
    ).scalar_one()
    impressions = (
        await session.execute(select(func.coalesce(func.sum(Ad.impressions), 0)))
    ).scalar_one()
    clicks = (
        await session.execute(select(func.coalesce(func.sum(Ad.clicks), 0)))
    ).scalar_one()
    lines = [
        "💰 <b>الإيرادات والتبرعات</b>\n",
        "الإعلانات: " + ("✅ مفعّلة" if ads_on else "⛔ معطّلة"),
        f"إعلانات نشطة: {active_ads} • ظهور: {impressions} • نقر: {clicks}",
        "ℹ️ لا توجد اشتراكات إجبارية ولا محتوى مدفوع، ولا إعلانات داخل نصوص القرآن.",
        "ℹ️ الإعلانات في بوت محتوى ديني تُدرّ مبالغ صغيرة جدًا (غالبًا أقل من تكلفة "
        "الاستضافة)، وقد تُضايق بعض المستخدمين فيتركون البوت. الأرقام أعلاه هي "
        "الحقيقة كما هي، لا توقّعًا.",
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
    kb.button(text="📣 إدارة الإعلانات", callback_data="adm:ads:list")
    kb.button(text="📝 ملفات البحث والنقاط", callback_data="adm:research")
    kb.button(text="🎁 منح نقاط", callback_data="adm:points")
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


# ---------------------------------------------------------------------------
# إدارة الإعلانات: إضافة، قائمة، إيقاف/تشغيل، حذف، وأرقام حقيقية
# ---------------------------------------------------------------------------

ADS_NOTE = (
    "سطر واحد أسفل القائمة الرئيسية فقط. لا يظهر داخل القرآن أو المصحف أو "
    "الأذكار أو الحديث أو مواقيت الصلاة، ولا يُرسل كرسالة من تلقاء نفسه."
)


def _ads_list_markup(ads: list[Ad]):
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ إعلان جديد", callback_data="adm:ads:new")
    for ad in ads:
        kb.button(text=f"⚙️ #{ad.id}", callback_data=f"adm:ads:item:{ad.id}")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="🔙 الإيرادات", callback_data="adm:revenue"))
    return kb.as_markup()


@router.callback_query(F.data == "adm:ads:list")
async def admin_ads_list(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "revenue.manage"):
        return
    await callback.answer()
    ads = (
        await session.execute(select(Ad).order_by(Ad.id.desc()).limit(10))
    ).scalars().all()
    on = await ads_service.ads_enabled(session)
    lines = [
        "📣 <b>الإعلانات</b>",
        f"المفتاح: {'✅ مفعّل' if on else '⛔ معطّل'}",
        ADS_NOTE,
        "",
    ]
    if not ads:
        lines.append("لا توجد إعلانات بعد. أضف واحدًا ليظهر للمستخدمين.")
    for ad in ads:
        state = "✅ نشط" if ad.is_active else "⛔ موقوف"
        lines.append(
            f"• #{ad.id} {state} — {html.escape(ad.text[:80])}\n"
            f"   👁 {ad.impressions} ظهور · 🔗 {ad.clicks} نقرة"
            + (f"\n   {html.escape(ad.url)}" if ad.url else "")
        )
    await callback.message.edit_text("\n".join(lines), reply_markup=_ads_list_markup(list(ads)))


@router.callback_query(F.data == "adm:ads:new")
async def admin_ads_new(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if not await guard(callback, session, "revenue.manage"):
        return
    await callback.answer()
    await state.set_state(RevenueStates.ad_text)
    await callback.message.edit_text(
        "📣 <b>إعلان جديد</b>\n1/2 — أرسل نص السطر (أقل من 200 حرف).\n"
        "مثال: مكتبة النور — مصاحف وهدايا بأسعار مناسبة.",
        reply_markup=InlineKeyboardBuilder()
        .row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:ads:list"))
        .as_markup(),
    )


@router.message(RevenueStates.ad_text, F.text)
async def admin_ads_text(message: Message, state: FSMContext) -> None:
    text = message.text.strip()
    if len(text) > 200:
        await message.answer("النص طويل. اجعله أقل من 200 حرف.")
        return
    await state.update_data(ad_text=text)
    await state.set_state(RevenueStates.ad_url)
    await message.answer(
        "2/2 — أرسل رابط الراعي (يبدأ بـhttps://) أو «-» بدون رابط:\n"
        "بدون رابط يظهر السطر نصًّا فقط بلا زر."
    )


@router.message(RevenueStates.ad_url, F.text)
async def admin_ads_url(message: Message, state: FSMContext, session: AsyncSession) -> None:
    raw = message.text.strip()
    data = await state.get_data()
    await state.clear()
    text = data.get("ad_text")
    if not text:
        await message.answer("انتهت الجلسة. ابدأ من جديد عبر لوحة الإيرادات.")
        return
    url = None
    if raw not in {"-", "بدون", "لا"}:
        if not (raw.startswith("http://") or raw.startswith("https://")):
            await message.answer("الرابط يجب أن يبدأ بـhttp:// أو https://. أعد الإضافة.")
            return
        url = raw[:300]
    ad = Ad(text=text[:200], url=url, is_active=True, created_by=message.from_user.id)
    session.add(ad)
    await session.flush()
    await log_admin_action(
        session, message.from_user.id, "ad_add", target_id=ad.id, details={"url": bool(url)}
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="📣 الإعلانات", callback_data="adm:ads:list")
    kb.button(text="🏠 الرئيسية", callback_data="menu:main")
    kb.adjust(2)
    await message.answer(
        f"✅ أُضيف الإعلان #{ad.id} وصار نشطًا. سيظهر أسفل القائمة الرئيسية.",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:ads:item:"))
async def admin_ads_item(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "revenue.manage"):
        return
    ad = await session.get(Ad, int(callback.data.split(":")[3]))
    if ad is None:
        await callback.answer("غير موجود.", show_alert=True)
        return
    await callback.answer()
    lines = [
        f"📣 <b>الإعلان #{ad.id}</b>",
        html.escape(ad.text),
        (f"الرابط: {html.escape(ad.url)}" if ad.url else "بدون رابط"),
        f"الحالة: {'✅ نشط' if ad.is_active else '⛔ موقوف'}",
        f"👁 الظهور: {ad.impressions} · 🔗 النقر: {ad.clicks}",
    ]
    kb = InlineKeyboardBuilder()
    kb.button(
        text="⛔ إيقاف مؤقت" if ad.is_active else "✅ تشغيل",
        callback_data=f"adm:ads:toggle:{ad.id}",
    )
    kb.button(text="🗑 حذف", callback_data=f"adm:ads:del:{ad.id}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="🔙 الإعلانات", callback_data="adm:ads:list"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("adm:ads:toggle:"))
async def admin_ads_toggle(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "revenue.manage"):
        return
    ad = await session.get(Ad, int(callback.data.split(":")[3]))
    if ad is None:
        await callback.answer("غير موجود.", show_alert=True)
        return
    ad.is_active = not ad.is_active
    await log_admin_action(
        session, callback.from_user.id, "ad_toggle", target_id=ad.id,
        details={"active": ad.is_active},
    )
    await callback.answer("تم التبديل.")
    await admin_ads_item(callback, session)


@router.callback_query(F.data.startswith("adm:ads:del:"))
async def admin_ads_delete_ask(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "revenue.manage"):
        return
    ad = await session.get(Ad, int(callback.data.split(":")[3]))
    if ad is None:
        await callback.answer("غير موجود.", show_alert=True)
        return
    await callback.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text="🗑 نعم، احذفه", callback_data=f"adm:ads:delok:{ad.id}")
    kb.button(text="❌ إلغاء", callback_data=f"adm:ads:item:{ad.id}")
    kb.adjust(2)
    await callback.message.edit_text(
        f"حذف الإعلان #{ad.id}؟\n{html.escape(ad.text)}\n\n"
        f"سيختفي فورًا، وتبقى أرقام ظهوره ونقراته في السجلات فقط.",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:ads:delok:"))
async def admin_ads_delete(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await guard(callback, session, "revenue.manage"):
        return
    ad = await session.get(Ad, int(callback.data.split(":")[3]))
    if ad is None:
        await callback.answer("غير موجود.", show_alert=True)
        return
    await session.delete(ad)
    await log_admin_action(
        session, callback.from_user.id, "ad_delete", target_id=ad.id
    )
    await callback.answer("حُذف.")
    await admin_ads_list(callback, session)


@router.callback_query(F.data == "adm:research")
async def admin_research_stats(callback: CallbackQuery, session: AsyncSession) -> None:
    """شاشة واحدة: المستخدمون، الملفات، النقاط القائمة، وأكثر الداعين."""
    if not await guard(callback, session, "revenue.view"):
        return
    await callback.answer()
    from bot.database.models import ResearchDoc, User
    from bot.services import points_service

    users = (await session.execute(select(func.count(User.id)))).scalar_one()
    docs = (
        await session.execute(
            select(func.count(ResearchDoc.id)).where(ResearchDoc.status == "ok")
        )
    ).scalar_one()
    failed = (
        await session.execute(
            select(func.count(ResearchDoc.id)).where(ResearchDoc.status == "failed")
        )
    ).scalar_one()
    outstanding = await points_service.outstanding(session)
    cfg = await points_service.settings(session)
    top = await points_service.top_inviters(session, 5)
    lines = [
        "📝 <b>ملفات البحث والنقاط</b>",
        f"المستخدمون: {users}",
        f"ملفات وُلّدت: {docs} • محاولات فاشلة: {failed}",
        f"النقاط القائمة (أرصدة المستخدمين): {outstanding}",
        f"الإعدادات: الملف {cfg['file_cost']} نقطة • الدعوة {cfg['referral_reward']} "
        f"• الحد اليومي {cfg['daily_limit']}",
        "",
    ]
    if top:
        lines.append("<b>أكثر الداعين</b>")
        for uid, count in top:
            user = await session.get(User, uid)
            name = (user.first_name if user else None) or str(uid)
            lines.append(f"• {html.escape(name)} — {count} دعوة")
    else:
        lines.append("لا دعوات بعد.")
    lines += [
        "",
        "ℹ️ كل نقطة مسجّلة في دفتر حركات (سبب ووقت)، فالرصيد قابل للتفسير.",
    ]
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🔙 الإيرادات", callback_data="adm:revenue"),
           InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"))
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


# ---------------------------------------------------------------------------
# منح نقاط: المالك يحدد المستخدم والمقدار والسبب، وكل شيء في دفتر الحركات
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "adm:points")
async def admin_points_start(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession
) -> None:
    if not await guard(callback, session, "revenue.manage"):
        return
    await callback.answer()
    await state.set_state(RevenueStates.grant_user)
    await callback.message.edit_text(
        "🎁 <b>منح نقاط</b>\n1/3 — أرسل معرّف المستخدم الرقمي أو @اسم_المستخدم.",
        reply_markup=InlineKeyboardBuilder()
        .row(InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:revenue"))
        .as_markup(),
    )


@router.message(RevenueStates.grant_user, F.text)
async def admin_points_user(
    message: Message, state: FSMContext, session: AsyncSession
) -> None:
    raw = message.text.strip().lstrip("@")
    user = None
    if raw.isdigit():
        user = await session.get(User, int(raw))
    if user is None and raw:
        user = (
            await session.execute(select(User).where(User.username == raw))
        ).scalar_one_or_none()
    if user is None:
        await message.answer(
            "لم أجد مستخدمًا بهذا المعرّف. أرسل رقم المعرّف أو @اسم_المستخدم."
        )
        return
    balance = await points_service.balance(session, user.id)
    name = user.first_name or str(user.id)
    await state.update_data(grant_target=user.id, grant_name=name)
    await state.set_state(RevenueStates.grant_amount)
    await message.answer(
        f"👤 {html.escape(name)} (id {user.id})\n"
        f"رصيده الآن: <b>{balance}</b> نقطة.\n"
        "2/3 — كم نقطة تمنحه؟ أرسل رقمًا."
    )


@router.message(RevenueStates.grant_amount, F.text)
async def admin_points_amount(message: Message, state: FSMContext) -> None:
    digits = "".join(ch for ch in message.text if ch.isdigit())
    if not digits:
        await message.answer("أرسل عدد النقاط كرقم، مثل 100.")
        return
    amount = int(digits)
    if amount <= 0 or amount > 1_000_000:
        await message.answer("المقدار غير منطقي. أرسل رقمًا بين 1 و1000000.")
        return
    await state.update_data(grant_amount=amount)
    await state.set_state(RevenueStates.grant_reason)
    await message.answer("3/3 — ما سبب المنح؟ (يُسجَّل في الدفتر، مثال: تعويض أو مكافأة)")


@router.message(RevenueStates.grant_reason, F.text)
async def admin_points_reason(
    message: Message, state: FSMContext, session: AsyncSession
) -> None:
    data = await state.get_data()
    await state.clear()
    target = data.get("grant_target")
    amount = int(data.get("grant_amount") or 0)
    if not target or amount <= 0:
        await message.answer("انتهت الجلسة. ابدأ من جديد من لوحة الإيرادات.")
        return
    reason = message.text.strip()[:80] or "منح من المالك"
    await points_service.add(session, int(target), amount, "grant", note=reason)
    await log_admin_action(
        session,
        message.from_user.id,
        "points_grant",
        target_id=int(target),
        details={"amount": amount, "reason": reason},
    )
    balance = await points_service.balance(session, int(target))
    kb = InlineKeyboardBuilder()
    kb.button(text="🎁 منح آخر", callback_data="adm:points")
    kb.button(text="🔙 الإيرادات", callback_data="adm:revenue")
    kb.adjust(2)
    await message.answer(
        f"✅ مُنح {amount} نقطة إلى {html.escape(str(data.get('grant_name') or target))}.\n"
        f"رصيده الآن: <b>{balance}</b> نقطة.\n"
        f"السبب المسجّل: {html.escape(reason)}",
        reply_markup=kb.as_markup(),
    )
