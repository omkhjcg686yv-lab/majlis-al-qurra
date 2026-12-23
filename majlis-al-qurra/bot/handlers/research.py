"""قسم ملفات البحث المدرسية بالنقاط، مع رابط دعوة يمنح نقاطًا."""
from __future__ import annotations

import html
import logging
import re
import time
from pathlib import Path

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import ResearchDoc
from bot.services import points_service, research_service
from bot.services.stats_service import record_event

logger = logging.getLogger(__name__)
router = Router(name="research")

TITLE = "🎓 ملفات البحث"


class ResearchStates(StatesGroup):
    topic = State()
    subject = State()
    pages = State()


def _valid_topic(text: str) -> tuple[bool, str]:
    topic = re.sub(r"\s+", " ", text).strip()
    if len(topic) < 3:
        return False, "الموضوع قصير جدًا. اكتب موضوعًا واضحًا من كلمتين على الأقل."
    if not re.search(r"[\u0600-\u06FFa-zA-Z]", topic):
        return False, "اكتب الموضوع بحروف عربية أو إنجليزية، لا أرقام أو رموز فقط."
    letters = re.sub(r"[^\u0600-\u06FFa-zA-Z]", "", topic)
    if len(set(letters)) < 3 or len(letters) < 4:
        return False, "لم أفهم الموضوع. اكتبه بجملة قصيرة مثل: أثر الطاقة المتجددة في مصر."
    if re.search(r"(.)\1{4,}", topic):
        return False, "الموضوع يبدو غير مفهوم. اكتبه بكلمات واضحة."
    return True, ""


async def _share_link(bot, user_id: int) -> str:
    try:
        me = await bot.me()
        username = me.username
    except Exception:  # noqa: BLE001
        username = "MajlisAlQurraBot"
    return f"https://t.me/{username}?start=ref_{user_id}"


async def _section_text(session: AsyncSession, user, link: str) -> str:
    cfg = await points_service.settings(session)
    balance = await points_service.balance(session, user.id)
    invited = await points_service.referral_count(session, user.id)
    cost_line = f"تكلفة الملف: {cfg['file_cost']} نقطة"
    return (
        f"<b>{TITLE}</b>\n\n"
        "اكتب موضوع البحث، وسأجهّز لك ملف Word منظمًا: صفحة عنوان، مقدمة، "
        "عناوين فرعية، خاتمة، وقائمة مصادر.\n\n"
        f"💰 نقاطك: <b>{balance}</b>\n"
        f"🎁 {cost_line}\n"
        f"👥 أصدقاء دعوتهم: <b>{invited}</b>\n"
        f"🔗 رابط دعوتك:\n<code>{html.escape(link)}</code>\n\n"
        f"كل صديق جديد يدخل من رابطك: +{cfg['referral_reward']} نقطة لك."
    )


def _section_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="📝 ملف بحث جديد", callback_data="res:new")
    kb.button(text="🔗 رابط دعوتي", callback_data="res:ref")
    kb.adjust(2)
    kb.row(
        InlineKeyboardButton(text="🔙 رجوع", callback_data="menu:main"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    return kb.as_markup()


@router.callback_query(F.data == "m:research")
async def research_home(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    await record_event(session, db_user.id, "section_open", "research")
    link = await _share_link(callback.bot, db_user.id)
    text = await _section_text(session, db_user, link)
    try:
        await callback.message.edit_text(text, reply_markup=_section_kb())
    except Exception:  # noqa: BLE001
        await callback.message.answer(text, reply_markup=_section_kb())


@router.callback_query(F.data == "res:ref")
async def research_referral(callback: CallbackQuery, session: AsyncSession, db_user) -> None:
    await callback.answer()
    link = await _share_link(callback.bot, db_user.id)
    invited = await points_service.referral_count(session, db_user.id)
    cfg = await points_service.settings(session)
    share = (
        "جرّب بوت مجلس القراء: قرآن وأذكار وأحاديث، وفيه قسم يجهّز لك ملف بحث "
        f"مدرسي منظمًا في دقائق. ادخل من رابطي: {link}"
    )
    kb = InlineKeyboardBuilder()
    kb.button(
        text="📤 إرسال الدعوة",
        url=f"https://t.me/share/url?url={link}&text=جرّب بوت مجلس القراء",
    )
    kb.adjust(1)
    kb.row(
        InlineKeyboardButton(text="🔙 رجوع", callback_data="m:research"),
        InlineKeyboardButton(text="🏠 الرئيسية", callback_data="menu:main"),
    )
    await callback.message.edit_text(
        f"<b>🔗 رابط دعوتك</b>\n<code>{html.escape(link)}</code>\n\n"
        f"👥 دعوت حتى الآن: <b>{invited}</b> صديقًا\n"
        f"كل صديق جديد: +{cfg['referral_reward']} نقطة (تُمنح مرة واحدة للصديق الجديد فقط).\n\n"
        f"<b>رسالة جاهزة للإرسال:</b>\n{html.escape(share)}",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "res:new")
async def research_new(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user
) -> None:
    await callback.answer()
    cfg = await points_service.settings(session)
    balance = await points_service.balance(session, db_user.id)
    if balance < cfg["file_cost"]:
        await callback.answer(
            f"تحتاج {cfg['file_cost']} نقطة. شارك رابطك مع أصدقائك لتكسب نقاطًا.",
            show_alert=True,
        )
        return
    daily = await points_service.docs_today(session, db_user.id)
    if daily >= cfg["daily_limit"]:
        await callback.answer(
            f"وصلت الحد اليومي ({cfg['daily_limit']} ملفات). عد غدًا.", show_alert=True
        )
        return
    await state.set_state(ResearchStates.topic)
    await callback.message.edit_text(
        "📝 <b>ملف بحث جديد</b>\n\n1/3 — اكتب موضوع البحث.\n"
        f"مثال: أثر الطاقة المتجددة في الاقتصاد المصري (حتى {cfg['max_topic']} حرفًا).",
        reply_markup=InlineKeyboardBuilder()
        .row(InlineKeyboardButton(text="🔙 رجوع", callback_data="m:research"))
        .as_markup(),
    )


@router.message(ResearchStates.topic, F.text)
async def research_topic(message: Message, state: FSMContext, session: AsyncSession) -> None:
    cfg = await points_service.settings(session)
    topic = message.text.strip()
    if len(topic) > cfg["max_topic"]:
        await message.answer(f"الموضوع طويل. اخترعه في أقل من {cfg['max_topic']} حرفًا.")
        return
    ok, why = _valid_topic(topic)
    if not ok:
        await message.answer(why)
        return
    await state.update_data(topic=topic)
    await state.set_state(ResearchStates.subject)
    await message.answer("2/3 — ما المادة؟ (أو أرسل «-» لتخطيها)")


@router.message(ResearchStates.subject, F.text)
async def research_subject(message: Message, state: FSMContext) -> None:
    raw = message.text.strip()
    subject = None if raw in {"-", "بدون", "تخطي"} else raw[:80]
    await state.update_data(subject=subject)
    await state.set_state(ResearchStates.pages)
    await message.answer(
        "3/3 — كم صفحة تريد؟ من 1 إلى 25 (أو «-» لخمس صفحات).\n"
        "كل صفحة محتوى حقيقي: تعريفات وأسباب وأمثلة وأرقام، لا حشو."
    )


@router.message(ResearchStates.pages, F.text)
async def research_pages(
    message: Message, state: FSMContext, session: AsyncSession, db_user
) -> None:
    raw = message.text.strip()
    cfg = await points_service.settings(session)
    if raw in {"-", "بدون"}:
        pages = cfg["default_pages"]
    else:
        digits = re.sub(r"[^0-9]", "", raw)
        if not digits:
            await message.answer("أرسل عدد الصفحات كرقم، مثل 5.")
            return
        pages = research_service.clamp_pages(int(digits))
    data = await state.get_data()
    await state.clear()
    topic = data.get("topic")
    if not topic:
        await message.answer("انتهت الجلسة. ابدأ من قسم ملفات البحث.")
        return
    await _generate(message, session, db_user, topic, data.get("subject"), pages, cfg)


async def _generate(
    message: Message,
    session: AsyncSession,
    db_user,
    topic: str,
    subject: str | None,
    pages: int,
    cfg: dict,
) -> None:
    daily = await points_service.docs_today(session, db_user.id)
    if daily >= cfg["daily_limit"]:
        await message.answer(f"وصلت الحد اليومي ({cfg['daily_limit']} ملفات). عد غدًا.")
        return
    cost = cfg["file_cost"]
    if not await points_service.spend(session, db_user.id, cost, "file"):
        await message.answer(
            f"تحتاج {cost} نقطة. شارك رابطك من قسم ملفات البحث لتكسب نقاطًا."
        )
        return
    await session.flush()

    status = await message.answer(
        f"⏳ جارٍ تجهيز «{html.escape(topic)}» ({pages} صفحات)… قد يأخذ دقائق."
    )
    path: Path | None = None
    last_edit = [0.0]

    async def on_progress(step: str, done: int, total: int) -> None:
        now = time.monotonic()
        if now - last_edit[0] < 8 and done < total:
            return
        last_edit[0] = now
        try:
            await status.edit_text(
                f"⏳ جارٍ تجهيز «{html.escape(topic)}» ({pages} صفحات)\n"
                f"المرحلة: {html.escape(step)} — {done}/{total}"
            )
        except Exception:  # noqa: BLE001
            pass

    try:
        data = await research_service.generate(
            topic, subject, pages, on_progress=on_progress
        )
        path = research_service.build_docx(
            data, student_name=db_user.first_name or "", subject=subject, pages=pages
        )
        session.add(
            ResearchDoc(
                user_id=db_user.id,
                topic=topic[:200],
                subject=subject,
                pages=pages,
                cost=cost,
                status="ok",
            )
        )
        await session.flush()
        await message.answer_document(
            FSInputFile(str(path), filename=f"{data['title'][:40]}.docx"),
            caption=(
                f"✅ <b>{html.escape(data['title'])}</b>\n"
                f"• الصفحات: {pages} • التكلفة: {cost} نقطة\n"
                "افتح الملف وعدّله كما تريد. راجع المصادر قبل التسليم."
            ),
        )
        await record_event(session, db_user.id, "research_file", topic[:60])
    except research_service.ResearchError as exc:
        if cost:
            await points_service.add(
                session, db_user.id, cost, "refund", note="تعذّر توليد الملف"
            )
            await session.flush()
        session.add(
            ResearchDoc(
                user_id=db_user.id,
                topic=topic[:200],
                subject=subject,
                pages=pages,
                cost=cost,
                status="failed",
            )
        )
        await message.answer(
            f"⚠️ {html.escape(str(exc))}"
            + (f"\nأُعيدت إليك {cost} نقطة." if cost else "")
        )
    except Exception:  # noqa: BLE001
        logger.exception("research generation failed for user %s", db_user.id)
        if cost:
            await points_service.add(
                session, db_user.id, cost, "refund", note="فشل غير متوقع"
            )
            await session.flush()
        await message.answer(
            "⚠️ تعذّر تجهيز الملف. "
            + (f"أُعيدت إليك {cost} نقطة. " if cost else "")
            + "حاول مرة أخرى."
        )
    finally:
        try:
            await status.delete()
        except Exception:  # noqa: BLE001
            pass
        if path is not None:
            try:
                path.unlink()
            except OSError:
                pass
