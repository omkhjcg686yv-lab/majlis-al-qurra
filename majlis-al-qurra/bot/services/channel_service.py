"""نشر القناة: البوت ينشر في قناة يملكها المالك من مكتبته هو، بجدول يحدده.

القناة والجدول محفوظان في القاعدة (channel_feeds)، فالمنشورات تستمر بعد أي
إعادة تشغيل. كل منشور يُسجَّل في channel_posts حتى لا يتكرر الحديث أو الذكر
نفسه، وحتى يرى المالك ماذا نُشر فعلًا.

القاعدة الصارمة: لا نشر إلا بعد التأكد أن البوت أدمن في القناة وله حق النشر.
وإن نقص شيء، يُقال للمالك بالعربي ما ينقص بالضبط، ولا يُنشر شيء.
"""
from __future__ import annotations

import html
import logging
import random
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config.settings import get_settings
from bot.database.models import (
    ChannelFeed,
    ChannelPost,
    Dhikr,
    DhikrCategory,
    Hadith,
    MahfilRecording,
)
from bot.services import quran_service

logger = logging.getLogger(__name__)

CONTENT_KINDS: dict[str, str] = {
    "recitations": "🎧 تلاوات",
    "hadith": "📜 أحاديث",
    "adhkar": "🌙 أذكار",
    "tafsir": "📖 تفسير آية",
    "wird": "📿 ورد اليوم",
}
DEFAULT_KINDS: list[str] = ["hadith", "adhkar", "tafsir"]

SCHEDULE_MODES: dict[str, str] = {
    "interval": "كل عدد ساعات",
    "daily": "وقت ثابت كل يوم",
}

# ما يحتاجه البوت فعلًا: النشر في قناة، والكتم والحذف في جروب
CHANNEL_RIGHTS: dict[str, str] = {"can_post_messages": "نشر المنشورات"}
GROUP_RIGHTS: dict[str, str] = {
    "can_restrict_members": "كتم وحظر الأعضاء",
    "can_delete_messages": "حذف الرسائل",
}

# آيات مشهورة لتفسيرها في المنشورات: ثابتة، فلا نختار آية غير موجودة
TAFSIR_AYAHS: list[tuple[int, int]] = [
    (1, 1), (2, 152), (2, 186), (2, 216), (2, 255), (2, 286),
    (3, 8), (3, 139), (3, 159), (3, 173), (3, 185),
    (4, 103), (5, 8), (6, 59), (6, 162), (7, 205), (8, 46), (9, 51),
    (10, 62), (12, 87), (13, 28), (14, 7), (15, 49), (16, 90), (16, 97),
    (17, 23), (18, 10), (18, 46), (20, 114), (21, 87), (23, 1), (24, 35),
    (25, 74), (29, 69), (31, 14), (33, 41), (33, 56), (36, 82), (39, 53),
    (40, 60), (41, 30), (49, 13), (55, 13), (59, 22), (62, 9), (65, 3),
    (67, 2), (87, 14), (94, 5), (103, 3), (112, 1),
]

REPEAT_WINDOW = 30  # نتجنّب آخر ٣٠ عنصرًا من كل نوع
FOOTER = "🕌 مجلس القراء"


# ------------------------------------------------------------------ صلاحيات

_BOT_ID: int | None = None


async def _bot_id(bot: Bot) -> int:
    """معرّف البوت مرة واحدة: me() عند بعض الإصدارات نداء شبكة في كل مرة."""
    global _BOT_ID
    if _BOT_ID is None:
        me = await bot.me()
        _BOT_ID = me.id
    return _BOT_ID


async def bot_rights(bot: Bot, chat_id: int, scope: str = "channel") -> dict:
    """هل البوت يستطيع العمل في هذه المحادثة؟ وما الناقص بالعربي؟"""
    info: dict = {
        "ok": False,
        "missing": [],
        "title": "",
        "username": None,
        "chat_type": "",
        "chat_id": chat_id,
    }
    try:
        chat = await bot.get_chat(chat_id)
    except Exception as exc:  # noqa: BLE001 - أي خطأ هنا يعني أن البوت لا يصل للقناة
        logger.warning("cannot read chat %s: %s", chat_id, exc)
        info["missing"].append(
            "البوت مش قادر يوصل للقناة. اتأكد إنه اتضاف فيها، وإن الآيدي أو المعرّف صح."
        )
        return info
    info["chat_id"] = chat.id  # المعرّف الرقمي الحقيقي، حتى لو المالك كتب @username
    info["title"] = getattr(chat, "title", None) or getattr(chat, "full_name", "") or str(chat_id)
    info["username"] = getattr(chat, "username", None)
    info["chat_type"] = getattr(chat, "type", "")
    try:
        member = await bot.get_chat_member(chat_id, await _bot_id(bot))
    except Exception as exc:  # noqa: BLE001
        logger.warning("cannot read bot membership in %s: %s", chat_id, exc)
        info["missing"].append("مش قادر أقرأ صلاحياتي في القناة. جرّب تاني بعد شوية.")
        return info
    status = getattr(member, "status", "")
    if status not in ("administrator", "creator"):
        info["missing"].append(
            "البوت مش أدمن في القناة. ارفعه أدمن: إدارة القناة ← المشرفون ← إضافة مشرف ← اختر البوت."
        )
        return info
    needed = CHANNEL_RIGHTS if scope == "channel" else GROUP_RIGHTS
    for attr, label in needed.items():
        if not bool(getattr(member, attr, False)):
            info["missing"].append(f"صلاحية «{label}» مقفولة للبوت. افتحها من صلاحيات المشرف.")
    if scope == "channel" and info["chat_type"] != "channel":
        info["missing"].append("ده مش قناة. ضيف البوت في قناة، مش جروب.")
    if scope == "group" and info["chat_type"] not in ("group", "supergroup"):
        info["missing"].append("ده مش جروب. ضيف البوت في جروب.")
    info["ok"] = not info["missing"]
    return info


def missing_text(rights: dict) -> str:
    if rights.get("ok"):
        return "✅ البوت أدمن وكل الصلاحيات المطلوبة موجودة."
    lines = ["⚠️ مش قادر أنشر دلوقتي، والناقص:"]
    for item in rights.get("missing") or []:
        lines.append(f"• {item}")
    return "\n".join(lines)


# ------------------------------------------------------------------ معرّفات

def parse_chat_ref(raw: str) -> int | str | None:
    """يحوّل ما يكتبه المالك إلى معرّف محادثة: -100… أو @username."""
    text = (raw or "").strip()
    if not text:
        return None
    text = text.replace("https://t.me/", "").replace("http://t.me/", "")
    text = text.replace("t.me/", "").strip().strip("/")
    if text.startswith("joinchat/"):
        return None
    if text.lstrip("-").isdigit():
        try:
            return int(text)
        except ValueError:
            return None
    if text.startswith("@"):
        return text
    if text and " " not in text and "/" not in text:
        return f"@{text}"
    return None


# ------------------------------------------------------------------ جدولة

def _tz(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "Africa/Cairo")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Africa/Cairo")


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def parse_hhmm(raw: str) -> time | None:
    text = (raw or "").strip().replace("٫", ":")
    for sep in (":", ".", " "):
        if sep in text:
            head, _, tail = text.partition(sep)
            if head.strip().isdigit() and tail.strip().isdigit():
                hh, mm = int(head), int(tail)
                if 0 <= hh <= 23 and 0 <= mm <= 59:
                    return time(hh, mm)
            return None
    if text.isdigit() and len(text) in (3, 4):
        hh, mm = int(text[:-2]), int(text[-2:])
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return time(hh, mm)
    return None


def is_due(feed: ChannelFeed, now_utc: datetime) -> bool:
    """حان وقت النشر في هذه القناة الآن؟"""
    if not feed.is_active:
        return False
    last = _aware(feed.last_published_at)
    if feed.schedule_mode == "daily":
        target = parse_hhmm(feed.daily_time) or time(9, 0)
        local_now = now_utc.astimezone(_tz(feed.timezone))
        slot = local_now.replace(hour=target.hour, minute=target.minute, second=0, microsecond=0)
        if local_now < slot:
            return False
        if last is None:
            return True
        return last.astimezone(_tz(feed.timezone)).date() < local_now.date()
    hours = max(1, int(feed.interval_hours or 6))
    if last is None:
        return True
    return now_utc - last >= timedelta(hours=hours)


# ------------------------------------------------------------------ محتوى

async def _recent_refs(session: AsyncSession, feed_id: int, kind: str) -> set[str]:
    rows = (
        await session.execute(
            select(ChannelPost.ref)
            .where(ChannelPost.feed_id == feed_id, ChannelPost.kind == kind)
            .order_by(ChannelPost.id.desc())
            .limit(REPEAT_WINDOW)
        )
    ).scalars().all()
    return {r for r in rows if r}


def _pick(candidates: list, used: set[str], ref_of) -> object | None:
    """أول عنصر لم يُنشر مؤخرًا؛ وإن استُنفدت القائمة نأخذ أول عنصر."""
    for item in candidates:
        if ref_of(item) not in used:
            return item
    return candidates[0] if candidates else None


async def _hadith_post(session: AsyncSession, feed: ChannelFeed) -> dict | None:
    used = await _recent_refs(session, feed.id, "hadith")
    rows = (
        await session.execute(
            select(Hadith)
            .where(Hadith.is_active.is_(True))
            .order_by(func.random())
            .limit(REPEAT_WINDOW)
        )
    ).scalars().all()
    row = _pick(list(rows), used, lambda h: f"h{h.id}")
    if row is None:
        return None
    meta = []
    if row.narrator:
        meta.append(html.escape(row.narrator))
    meta.append(html.escape(row.source or ""))
    if row.grade:
        meta.append(html.escape(row.grade))
    lines = [
        "📜 <b>حديث اليوم</b>",
        "",
        f"«{html.escape(row.text)}»",
        "",
        "— " + " · ".join([m for m in meta if m]),
    ]
    if row.book:
        book = html.escape(row.book)
        if row.number:
            book += f" — رقم {html.escape(str(row.number))}"
        lines.append(book)
    lines += ["", FOOTER]
    return {"kind": "hadith", "ref": f"h{row.id}", "title": "حديث", "text": "\n".join(lines), "media": None}


async def _adhkar_post(session: AsyncSession, feed: ChannelFeed) -> dict | None:
    used = await _recent_refs(session, feed.id, "adhkar")
    rows = (
        await session.execute(
            select(Dhikr, DhikrCategory.title)
            .join(DhikrCategory, Dhikr.category_id == DhikrCategory.id)
            .where(Dhikr.is_active.is_(True), DhikrCategory.is_active.is_(True))
            .order_by(func.random())
            .limit(REPEAT_WINDOW)
        )
    ).all()
    picked = _pick(list(rows), used, lambda pair: f"d{pair[0].id}")
    if picked is None:
        return None
    row, category_title = picked
    lines = [f"🌙 <b>{html.escape(category_title or 'ذكر')}</b>", "", f"«{html.escape(row.text)}»"]
    if (row.repeat_count or 1) > 1:
        lines.append(f"\nتُقال {row.repeat_count} مرات.")
    if row.source:
        lines.append(f"\n{html.escape(row.source)}")
    lines += ["", FOOTER]
    return {"kind": "adhkar", "ref": f"d{row.id}", "title": "ذكر", "text": "\n".join(lines), "media": None}


async def _tafsir_post(session: AsyncSession, feed: ChannelFeed) -> dict | None:
    used = await _recent_refs(session, feed.id, "tafsir")
    published = (
        await session.execute(
            select(func.count(ChannelPost.id)).where(
                ChannelPost.feed_id == feed.id, ChannelPost.kind == "tafsir"
            )
        )
    ).scalar_one()
    start = int(published or 0) % len(TAFSIR_AYAHS)
    ordered = TAFSIR_AYAHS[start:] + TAFSIR_AYAHS[:start]
    for surah, ayah in ordered[:6]:
        ref = f"{surah}:{ayah}"
        if ref in used:
            continue
        verse = await quran_service.get_ayah(surah, ayah)
        if not verse or not verse.get("text"):
            continue
        tafsir = await quran_service.get_tafsir(surah, ayah)
        info = quran_service.surah_info(surah)
        surah_name = info.name if info else f"سورة {surah}"
        lines = [
            "📖 <b>تفسير آية</b>",
            "",
            f"﴿{html.escape(verse['text'])}﴾",
            f"<i>{html.escape(surah_name)} — الآية {ayah}</i>",
        ]
        if tafsir:
            lines += ["", html.escape(tafsir)]
        lines += ["", FOOTER]
        return {
            "kind": "tafsir",
            "ref": ref,
            "title": f"{surah_name}: {ayah}",
            "text": "\n".join(lines),
            "media": None,
        }
    return None


async def _recitations_post(session: AsyncSession, feed: ChannelFeed) -> dict | None:
    used = await _recent_refs(session, feed.id, "recitations")
    rows = (
        await session.execute(
            select(MahfilRecording)
            .where(
                MahfilRecording.file_id != "",
                MahfilRecording.needs_reimport.is_(False),
            )
            .order_by(func.random())
            .limit(REPEAT_WINDOW)
        )
    ).scalars().all()
    row = _pick(list(rows), used, lambda r: f"m{r.id}")
    if row is None:
        return None
    caption = f"🎧 <b>{html.escape(row.title)}</b>\n\n{FOOTER}"
    return {
        "kind": "recitations",
        "ref": f"m{row.id}",
        "title": row.title,
        "text": caption,
        "media": {"kind": row.media_kind or "audio", "file_id": row.file_id, "title": row.title},
    }


async def _wird_post(session: AsyncSession, feed: ChannelFeed) -> dict | None:
    today = datetime.now(timezone.utc).date()
    page = (today.toordinal() % 604) + 1
    try:
        verses = await quran_service.get_page_verses(page)
    except Exception as exc:  # noqa: BLE001 - الشبكة قد تفشل، والمنشور ليس إلزاميًا
        logger.warning("wird page %s failed: %s", page, exc)
        return None
    if not verses:
        return None
    head = verses[:4]
    body = "\n".join(f"﴿{html.escape(v['text'])}﴾" for v in head if v.get("text"))
    if not body:
        return None
    surah_name = head[0].get("surah_name") or ""
    lines = [
        f"📿 <b>ورد اليوم — صفحة {page}</b>",
        "",
        body,
    ]
    if surah_name:
        lines.insert(2, f"<i>{html.escape(surah_name)}</i>")
    lines += ["", "اقرأ الصفحة كاملة من المصحف في البوت.", "", FOOTER]
    return {
        "kind": "wird",
        "ref": f"p{page}",
        "title": f"صفحة {page}",
        "text": "\n".join(lines),
        "media": None,
    }


BUILDERS = {
    "hadith": _hadith_post,
    "adhkar": _adhkar_post,
    "tafsir": _tafsir_post,
    "recitations": _recitations_post,
    "wird": _wird_post,
}


async def build_post(session: AsyncSession, feed: ChannelFeed, kind: str) -> dict | None:
    builder = BUILDERS.get(kind)
    if builder is None:
        return None
    try:
        return await builder(session, feed)
    except Exception:  # noqa: BLE001 - نوع واحد فشل لا يوقف بقية الأنواع
        logger.exception("building a %s post failed for feed %s", kind, feed.id)
        return None


async def build_posts(session: AsyncSession, feed: ChannelFeed, count: int) -> list[dict]:
    """منشورات هذه الدورة: نوع بعد نوع، ونتجاوز النوع الذي لا يجد محتوى."""
    kinds = [k for k in (feed.content_types or []) if k in BUILDERS] or list(DEFAULT_KINDS)
    posts: list[dict] = []
    for index in range(max(1, int(count or 1))):
        order = kinds[index % len(kinds):] + kinds[: index % len(kinds)]
        for kind in order:
            post = await build_post(session, feed, kind)
            if post:
                posts.append(post)
                break
    return posts


# ------------------------------------------------------------------ نشر

async def send_post(bot: Bot, chat_id: int, post: dict) -> int | None:
    text = post.get("text") or ""
    media = post.get("media")
    if not media:
        sent = await bot.send_message(chat_id, text, disable_web_page_preview=True)
        return getattr(sent, "message_id", None)
    caption = text if len(text) <= 1024 else text[:1020] + "…"
    kind = media.get("kind") or "audio"
    file_id = media["file_id"]
    if kind == "voice":
        sent = await bot.send_voice(chat_id, file_id, caption=caption)
    elif kind == "video":
        sent = await bot.send_video(chat_id, file_id, caption=caption)
    elif kind == "document":
        sent = await bot.send_document(chat_id, file_id, caption=caption)
    else:
        sent = await bot.send_audio(chat_id, file_id, caption=caption, title=media.get("title") or "")
    return getattr(sent, "message_id", None)


async def publish_now(
    bot: Bot,
    session: AsyncSession,
    feed: ChannelFeed,
    count: int | None = None,
) -> dict:
    """ينشر دورة واحدة الآن: يتحقق من الصلاحيات، ينشر، ويسجّل كل منشور."""
    rights = await bot_rights(bot, feed.chat_id, scope="channel")
    if not rights.get("ok"):
        message = " · ".join(rights.get("missing") or [])
        feed.last_error = message[:255]
        await session.commit()
        return {"ok": False, "published": [], "error": message, "rights": rights}

    posts = await build_posts(session, feed, count if count is not None else feed.posts_per_run)
    if not posts:
        feed.last_error = "مفيش محتوى جاهز للنشر في الأنواع المختارة."
        await session.commit()
        return {"ok": False, "published": [], "error": feed.last_error, "rights": rights}

    published: list[dict] = []
    errors: list[str] = []
    for post in posts:
        try:
            message_id = await send_post(bot, feed.chat_id, post)
        except TelegramForbiddenError as exc:
            errors.append("البوت ممنوع من النشر في القناة. تأكد إنه لسه أدمن.")
            logger.warning("forbidden to post in %s: %s", feed.chat_id, exc)
            break
        except TelegramBadRequest as exc:
            logger.warning("telegram rejected a %s post in %s: %s", post["kind"], feed.chat_id, exc)
            if post["kind"] == "recitations":
                await _mark_recording_broken(session, post["ref"])
            errors.append("منشور واحد اترفض من تيليجرام واتخطيناه.")
            continue
        except Exception as exc:  # noqa: BLE001
            logger.exception("posting to %s failed", feed.chat_id)
            errors.append(f"خطأ في الإرسال: {exc}")
            break
        session.add(
            ChannelPost(
                feed_id=feed.id,
                kind=post["kind"],
                ref=post["ref"],
                title=(post.get("title") or "")[:200],
                message_id=message_id,
            )
        )
        published.append({"kind": post["kind"], "title": post.get("title") or "", "message_id": message_id})

    feed.last_published_at = datetime.now(timezone.utc)
    feed.last_error = errors[0][:255] if errors else None
    await session.commit()
    return {"ok": bool(published), "published": published, "error": errors[0] if errors else "", "rights": rights}


async def _mark_recording_broken(session: AsyncSession, ref: str) -> None:
    if not ref.startswith("m"):
        return
    try:
        recording_id = int(ref[1:])
    except ValueError:
        return
    row = await session.get(MahfilRecording, recording_id)
    if row is not None:
        row.needs_reimport = True
        await session.commit()


# ------------------------------------------------------------------ إدارة

async def list_feeds(session: AsyncSession) -> list[ChannelFeed]:
    return list(
        (
            await session.execute(select(ChannelFeed).order_by(ChannelFeed.id))
        ).scalars().all()
    )


async def get_feed(session: AsyncSession, feed_id: int) -> ChannelFeed | None:
    return await session.get(ChannelFeed, feed_id)


async def get_feed_by_chat(session: AsyncSession, chat_id: int) -> ChannelFeed | None:
    return (
        await session.execute(select(ChannelFeed).where(ChannelFeed.chat_id == chat_id))
    ).scalar_one_or_none()


async def ensure_feed(
    session: AsyncSession,
    chat_id: int,
    *,
    title: str = "",
    username: str | None = None,
    owner_id: int = 0,
) -> ChannelFeed:
    feed = await get_feed_by_chat(session, chat_id)
    if feed is None:
        feed = ChannelFeed(
            chat_id=chat_id,
            title=title[:200],
            username=username,
            owner_id=owner_id,
            content_types=list(DEFAULT_KINDS),
            timezone=get_settings().default_timezone,
        )
        session.add(feed)
    else:
        if title:
            feed.title = title[:200]
        if username:
            feed.username = username
        if owner_id and not feed.owner_id:
            feed.owner_id = owner_id
    await session.commit()
    return feed


def toggle_kind(feed: ChannelFeed, kind: str) -> bool:
    """يضيف/يشيل نوع محتوى، ويضمن ألا تبقى القناة بلا أنواع."""
    if kind not in CONTENT_KINDS:
        return False
    current = [k for k in (feed.content_types or []) if k in CONTENT_KINDS]
    if kind in current:
        if len(current) == 1:
            return False
        current.remove(kind)
    else:
        current.append(kind)
    feed.content_types = current
    return True


def default_wird_time(tz_name: str | None = None) -> str:
    return "09:00"


async def next_run_text(feed: ChannelFeed, now_utc: datetime | None = None) -> str:
    now = now_utc or datetime.now(timezone.utc)
    if not feed.is_active:
        return "متوقفة"
    if is_due(feed, now):
        return "الدورة جاهزة الآن"
    last = _aware(feed.last_published_at) or now
    if feed.schedule_mode == "daily":
        target = parse_hhmm(feed.daily_time) or time(9, 0)
        local = now.astimezone(_tz(feed.timezone))
        slot = local.replace(hour=target.hour, minute=target.minute, second=0, microsecond=0)
        if slot <= local:
            slot += timedelta(days=1)
        return slot.strftime("%Y-%m-%d %H:%M")
    nxt = last + timedelta(hours=max(1, int(feed.interval_hours or 6)))
    return nxt.astimezone(_tz(feed.timezone)).strftime("%Y-%m-%d %H:%M")


def today_local(feed: ChannelFeed) -> date:
    return datetime.now(timezone.utc).astimezone(_tz(feed.timezone)).date()
