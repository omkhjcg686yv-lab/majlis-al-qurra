"""إدارة الجروبات من جوه البوت: كتم، حظر، طرد، مسح، ترحيب، وقوائم.

الكلمات عربية بسيطة زي ما المالك بيكتبها (اكتم، احظر، اطرد، امسح)، ومعاها
أوامر لاتينية مختصرة (/mute, /ban, /kick, /del) لأنها تعمل حتى لو وضع
الخصوصية في البوت مفعّل.

قاعدتان لا تُخترقان:
• لا تنفيذ إلا إذا كان البوت أدمن وله الصلاحية المطلوبة؛ وإن نقصت، رسالة
  عربية تقول الناقص بالضبط.
• لا تنفيذ إلا من مشرف في الجروب، ولا على مشرف أو على البوت نفسه.
"""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import ChatMemberUpdated, ChatPermissions, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import GroupChatSettings, GroupSanction
from bot.services import channel_service

logger = logging.getLogger(__name__)

router = Router(name="group_admin")

GROUP_TYPES = {"group", "supergroup"}

DEFAULT_WELCOME = (
    "أهلاً وسهلاً يا {name} في {chat} 🌙\n"
    "اتفضل اقرأ رسائل الجروب المثبّتة، وربنا يبارك فيك."
)

# الكلمة الأولى ← الأمر. المفاتيح مكتوبة بعد التطبيع (بلا تشكيل ولا همزات).
KEYWORDS: dict[str, str] = {
    "اكتم": "mute", "كتم": "mute", "قيد": "mute", "mute": "mute",
    "احظر": "ban", "حظر": "ban", "ban": "ban",
    "اطرد": "kick", "طرد": "kick", "kick": "kick",
    "امسح": "delete", "مسح": "delete", "del": "delete", "delete": "delete",
    "الترحيب": "welcome", "ترحيب": "welcome", "welcome": "welcome",
    "المكتومين": "muted_list", "مكتومين": "muted_list", "muted": "muted_list",
    "المحظورين": "banned_list", "محظورين": "banned_list", "banned": "banned_list",
    "منع": "banword", "المنع": "words_list", "الكلمات": "words_list",
    "شيل": "unbanword",
}

ACTION_TITLES = {
    "mute": "الكتم",
    "ban": "الحظر",
    "kick": "الطرد",
    "delete": "المسح",
}

_DIACRITICS = re.compile("[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

DURATION_MINUTES = {
    "د": 1, "دقيقه": 1, "دقايق": 1, "دقيقتين": 2, "دقائق": 1,
    "س": 60, "ساعه": 60, "ساعتين": 120, "ساعات": 60,
    "يوم": 1440, "يومين": 2880, "ايام": 1440,
    "اسبوع": 10080, "اسابيع": 10080,
    "شهر": 43200,
}
PERMANENT_WORDS = {"دائم", "دايم", "دائمه", "permanent", "forever", "نهائي"}


def normalize(word: str) -> str:
    text = (word or "").strip().lower().lstrip("/").split("@")[0]
    text = _DIACRITICS.sub("", text)
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    text = text.replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    return text


def _minutes(token: str) -> int | None:
    """يحوّل «10 د» أو «ساعتين» إلى دقائق. None يعني دائمًا."""
    raw = (token or "").strip().translate(_DIGITS)
    norm = normalize(raw)
    if norm in PERMANENT_WORDS:
        return None
    match = re.match(r"^(\d+)([^\d]*)$", raw)
    if match:
        amount = int(match.group(1))
        unit = normalize(match.group(2) or "دقيقه")
        unit_minutes = DURATION_MINUTES.get(unit, 1)
        return max(1, amount * unit_minutes)
    return DURATION_MINUTES.get(norm, 60)


def duration_text(minutes: int | None) -> str:
    if minutes is None:
        return "دائم"
    if minutes % 1440 == 0:
        return f"{minutes // 1440} يوم"
    if minutes % 60 == 0:
        return f"{minutes // 60} ساعة"
    return f"{minutes} دقيقة"


# ------------------------------------------------------------------ مساعدات

async def _settings_row(session: AsyncSession, chat, owner_id: int = 0) -> GroupChatSettings:
    row = (
        await session.execute(
            select(GroupChatSettings).where(GroupChatSettings.chat_id == chat.id)
        )
    ).scalar_one_or_none()
    if row is None:
        row = GroupChatSettings(
            chat_id=chat.id,
            title=(getattr(chat, "title", "") or "")[:200],
            owner_id=owner_id,
            banned_words=[],
        )
        session.add(row)
        await session.commit()
    return row


async def _is_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
    except Exception:  # noqa: BLE001
        return False
    return getattr(member, "status", "") in ("creator", "administrator")


async def _bot_rights(bot: Bot, chat_id: int) -> dict:
    return await channel_service.bot_rights(bot, chat_id, scope="group")


async def _reply(message: Message, text: str) -> None:
    try:
        await message.reply(text, disable_web_page_preview=True)
    except Exception:  # noqa: BLE001 - الرد قد يفشل، ولا يجب أن يوقف التنفيذ
        logger.warning("could not reply in chat %s", message.chat.id)


async def _resolve_target(bot: Bot, message: Message, tokens: list[str]) -> tuple[int | None, str, str]:
    """الهدف: العضو المردود عليه، أو @اسم، أو رقم الآيدي. يرجع (id، الاسم، خطأ)."""
    reply = message.reply_to_message
    if reply is not None and reply.from_user is not None:
        user = reply.from_user
        return user.id, user.full_name, ""
    for entity in message.entities or []:
        if entity.type == "text_mention" and entity.user is not None:
            return entity.user.id, entity.user.full_name, ""
        if entity.type == "mention":
            handle = (message.text or "")[entity.offset: entity.offset + entity.length]
            try:
                chat = await bot.get_chat(handle)
            except Exception:  # noqa: BLE001
                return None, "", (
                    f"مش لاقي الحساب {handle}. جرّب تردّ على رسالة العضو وتكتب الأمر."
                )
            name = getattr(chat, "full_name", "") or getattr(chat, "title", "") or handle
            return chat.id, name, ""
    for token in tokens:
        clean = token.strip().translate(_DIGITS)
        if clean.lstrip("-").isdigit():
            return int(clean), clean, ""
    return None, "", (
        "مش عارف تقصد مين. اردّ على رسالة العضو، أو اكتب @اسمه، أو الآيدي الرقمي."
    )


def _record(
    session: AsyncSession,
    message: Message,
    user_id: int,
    user_name: str,
    kind: str,
    until: datetime | None,
    reason: str,
) -> None:
    session.add(
        GroupSanction(
            chat_id=message.chat.id,
            user_id=user_id,
            user_name=(user_name or "")[:160],
            kind=kind,
            until=until,
            reason=(reason or "")[:200],
            by_id=message.from_user.id if message.from_user else 0,
        )
    )


async def _execute(
    bot: Bot,
    session: AsyncSession,
    message: Message,
    action: str,
    user_id: int,
    user_name: str,
    minutes: int | None,
    reason: str,
) -> str:
    """ينفّذ العقوبة ويرجع نص الرد."""
    chat_id = message.chat.id
    until = (
        datetime.now(timezone.utc) + timedelta(minutes=minutes) if minutes is not None else None
    )
    if action == "mute":
        await bot.restrict_chat_member(
            chat_id,
            user_id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=until,
        )
        _record(session, message, user_id, user_name, "mute", until, reason)
        return f"🔇 اتكتم {html.escape(user_name)} — المدة: {duration_text(minutes)}."
    if action == "ban":
        await bot.ban_chat_member(chat_id, user_id, until_date=until)
        _record(session, message, user_id, user_name, "ban", until, reason)
        return f"🚫 اتحظر {html.escape(user_name)} — المدة: {duration_text(minutes)}."
    if action == "kick":
        await bot.ban_chat_member(chat_id, user_id)
        await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
        _record(session, message, user_id, user_name, "kick", None, reason)
        return f"👋 اتطرد {html.escape(user_name)}، ويقدر يرجع تاني."
    raise ValueError(action)


# ------------------------------------------------------------------ الأوامر

@router.message(F.chat.type.in_(GROUP_TYPES), F.text)
async def group_command(message: Message, session: AsyncSession, bot: Bot) -> None:
    tokens = (message.text or "").split()
    if not tokens:
        return
    head = normalize(tokens[0])
    action = KEYWORDS.get(head)
    settings_row = await _settings_row(session, message.chat)
    if action is None:
        await _watch_words(message, session, settings_row, bot)
        return

    actor_id = message.from_user.id if message.from_user else 0
    if not await _is_admin(bot, message.chat.id, actor_id):
        return  # غير المشرفين لا يُردّ عليهم: الجروب مش مكان جدال

    rest = tokens[1:]
    if action in ("welcome", "words_list", "muted_list", "banned_list"):
        await _settings_command(message, session, bot, action, rest, settings_row)
        return
    if action in ("banword", "unbanword"):
        await _word_command(message, session, action, rest, settings_row)
        return

    rights = await _bot_rights(bot, message.chat.id)
    if not rights.get("ok"):
        await _reply(
            message,
            "⚠️ <b>مش هقدر أنفّذ</b>\n" + channel_service.missing_text(rights),
        )
        return

    if action == "delete":
        reply = message.reply_to_message
        if reply is None:
            await _reply(message, "🗑 اردّ على الرسالة اللي عايز أمسحها واكتب «امسح».")
            return
        try:
            await bot.delete_message(message.chat.id, reply.message_id)
            await bot.delete_message(message.chat.id, message.message_id)
        except TelegramBadRequest as exc:
            logger.warning("delete failed in %s: %s", message.chat.id, exc)
            await _reply(message, "⚠️ مش قادر أمسح الرسالة دي (قديمة جدًا أو مش مسموح).")
            return
        return

    user_id, user_name, error = await _resolve_target(bot, message, rest)
    if error:
        await _reply(message, f"⚠️ {error}")
        return
    if user_id == actor_id:
        await _reply(message, "مش هعمل ده في نفسك.")
        return
    if user_id == await channel_service._bot_id(bot):
        await _reply(message, "ده أنا 🙂")
        return
    if await _is_admin(bot, message.chat.id, user_id):
        await _reply(message, "مش هعمل ده في مشرف. اشيل الإشراف الأول لو لازم.")
        return

    # التوكن اللي حدّد الهدف (الآيدي أو @الاسم) مش مدة، فما نقراهوش كوقت
    remaining = [
        t for t in rest
        if not (t.lstrip("-").translate(_DIGITS).isdigit() and int(t.lstrip("-").translate(_DIGITS)) == user_id)
        and not t.startswith("@")
    ]
    duration_token = next((t for t in remaining if _looks_like_duration(t)), "")
    minutes = _minutes(duration_token) if duration_token else (None if action == "kick" else 60)
    reason = " ".join(t for t in remaining if t != duration_token).strip()[:200]
    try:
        answer = await _execute(
            bot, session, message, action, user_id, user_name, minutes, reason
        )
    except TelegramForbiddenError:
        await _reply(message, "⚠️ تيليجرام رفض التنفيذ: اتأكد إن البوت أدمن وله حق تقييد الأعضاء.")
        return
    except TelegramBadRequest as exc:
        logger.warning("group action %s failed in %s: %s", action, message.chat.id, exc)
        await _reply(message, "⚠️ مش قادر أنفّذ ده. اتأكد إن الصلاحيات مظبوطة وإن العضو مش مشرف.")
        return
    await session.commit()
    await _reply(message, answer)


def _looks_like_duration(token: str) -> bool:
    raw = (token or "").strip().translate(_DIGITS)
    if normalize(raw) in PERMANENT_WORDS:
        return True
    match = re.match(r"^(\d+)\s*([^\d]*)$", raw)
    if match:
        # رقم مجرّد طويل هو آيدي عضو، مش مدة
        return bool(match.group(2)) or len(match.group(1)) <= 4
    return normalize(raw) in DURATION_MINUTES


async def _settings_command(
    message: Message,
    session: AsyncSession,
    bot: Bot,
    action: str,
    rest: list[str],
    settings_row: GroupChatSettings,
) -> None:
    chat_id = message.chat.id
    if action == "welcome":
        if not rest:
            settings_row.welcome_enabled = not settings_row.welcome_enabled
            await session.commit()
            state = "✅ مفعّل" if settings_row.welcome_enabled else "⏸️ متوقف"
            await _reply(message, f"الترحيب بقى {state}.")
            return
        text = " ".join(rest).strip()
        if text in ("مسح", "حذف", "افتراضي"):
            settings_row.welcome_text = ""
            await session.commit()
            await _reply(message, "رجّعت نص الترحيب الافتراضي.")
            return
        settings_row.welcome_text = text[:900]
        settings_row.welcome_enabled = True
        await session.commit()
        await _reply(message, "✅ حفظت نص الترحيب. استخدم {name} لاسم العضو و{chat} لاسم الجروب.")
        return
    if action == "words_list":
        words = list(settings_row.banned_words or [])
        if not words:
            await _reply(message, "مفيش كلمات ممنوعة. ضيف كلمة بـ: «منع كلمة».")
            return
        listing = " · ".join(html.escape(w) for w in words[:40])
        await _reply(message, f"🚫 <b>الكلمات الممنوعة</b>\n{listing}\n\nتشيل واحدة بـ: «شيل منع الكلمة».")
        return
    now = datetime.now(timezone.utc)
    kind = "mute" if action == "muted_list" else "ban"
    rows = (
        await session.execute(
            select(GroupSanction)
            .where(GroupSanction.chat_id == chat_id, GroupSanction.kind == kind)
            .order_by(GroupSanction.id.desc())
            .limit(30)
        )
    ).scalars().all()
    active = []
    for row in rows:
        until = row.until
        if until is not None:
            until = until if until.tzinfo else until.replace(tzinfo=timezone.utc)
            if until <= now:
                continue
        active.append(row)
    if not active:
        await _reply(message, "القائمة فاضية.")
        return
    lines = [f"<b>{'🔇 المكتومين' if kind == 'mute' else '🚫 المحظورين'}</b>"]
    for row in active:
        expiry = "دائم" if row.until is None else row.until.strftime("%Y-%m-%d %H:%M")
        lines.append(
            f"• {html.escape(row.user_name or str(row.user_id))} — <code>{row.user_id}</code> — {expiry}"
        )
    await _reply(message, "\n".join(lines))


async def _word_command(
    message: Message,
    session: AsyncSession,
    action: str,
    rest: list[str],
    settings_row: GroupChatSettings,
) -> None:
    words = [w for w in (settings_row.banned_words or [])]
    # «منع كلمة سباب» و«منع سباب» نفس المعنى
    tokens = list(rest)
    if tokens and normalize(tokens[0]) in ("كلمه", "كلمة"):
        tokens = tokens[1:]
    phrase = " ".join(tokens).strip()
    if action == "banword":
        if not phrase:
            await _reply(message, "اكتب الكلمة بعد الأمر: «منع كلمة».")
            return
        if phrase in words:
            await _reply(message, "الكلمة دي ممنوعة بالفعل.")
            return
        words.append(phrase[:60])
        settings_row.banned_words = words
        await session.commit()
        await _reply(message, f"✅ منعت الكلمة: <b>{html.escape(phrase)}</b>")
        return
    target = phrase.replace("منع", "").strip()
    if not target:
        await _reply(message, "اكتب: «شيل منع الكلمة».")
        return
    if target not in words:
        await _reply(message, "الكلمة دي مش في القائمة.")
        return
    words.remove(target)
    settings_row.banned_words = words
    await session.commit()
    await _reply(message, f"✅ شلت المنع عن: <b>{html.escape(target)}</b>")


async def _watch_words(
    message: Message,
    session: AsyncSession,
    settings_row: GroupChatSettings,
    bot: Bot,
) -> None:
    words = [w for w in (settings_row.banned_words or []) if w]
    if not words:
        return
    text = normalize(message.text or "")
    hit = next((w for w in words if normalize(w) and normalize(w) in text), None)
    if hit is None:
        return
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:  # noqa: BLE001
        logger.info("could not delete a banned-word message in %s", message.chat.id)
        return
    name = message.from_user.full_name if message.from_user else "العضو"
    await _reply(message, f"⚠️ {html.escape(name)}، الكلمة دي ممنوعة هنا.")


# ------------------------------------------------------------------ الترحيب

@router.message(F.chat.type.in_(GROUP_TYPES), F.new_chat_members)
async def welcome_new_members(message: Message, session: AsyncSession) -> None:
    settings_row = await _settings_row(session, message.chat)
    if not settings_row.welcome_enabled:
        return
    template = settings_row.welcome_text or DEFAULT_WELCOME
    for member in message.new_chat_members or []:
        if getattr(member, "is_bot", False):
            continue
        text = (
            template.replace("{name}", html.escape(member.full_name))
            .replace("{chat}", html.escape(message.chat.title or ""))
        )
        await message.answer(text)


@router.my_chat_member(F.chat.type.in_(GROUP_TYPES))
async def group_bot_added(update: ChatMemberUpdated, session: AsyncSession, bot: Bot) -> None:
    """البوت اتضاف جروب: نسجّل الإعدادات ونقول للمالك إيه الناقص."""
    status = getattr(update.new_chat_member, "status", "")
    if status not in ("administrator", "member"):
        return
    row = await _settings_row(session, update.chat, owner_id=update.from_user.id if update.from_user else 0)
    rights = await _bot_rights(bot, update.chat.id)
    note = channel_service.missing_text(rights)
    try:
        await bot.send_message(
            row.owner_id or update.from_user.id,
            "👥 <b>البوت بقى في جروب جديد</b>\n\n"
            f"<b>{html.escape(update.chat.title or str(update.chat.id))}</b>\n\n"
            f"{note}\n\n"
            "الأوامر: اكتم · احظر · اطرد · امسح · الترحيب · المكتومين · المحظورين · منع",
        )
    except Exception:  # noqa: BLE001
        logger.warning("could not notify about the new group %s", update.chat.id)
