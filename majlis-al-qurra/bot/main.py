"""نقطة تشغيل البوت: تسجيل الوسائط، المسارات، العمال الخلفيين، التشغيل بـ Polling أو Webhook."""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import time

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from bot.config.settings import get_settings
from bot.database.db import close_db, get_session_factory, init_db
from bot.handlers import build_root_router
from bot.middleware.app import AppMiddleware
from bot.middleware.state_clear import ClearStateMiddleware
from bot.scheduler.broadcasts import broadcast_loop
from bot.scheduler.channels import channel_loop
from bot.scheduler.inspirations import inspiration_loop
from bot.scheduler.notifications import notification_loop
from bot.services.hadith_bootstrap import ensure_hadith_library
from bot.services.seed_service import seed_all
from bot.web import exam_results, relay, tunnel

logger = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="start", description="القائمة الرئيسية"),
    BotCommand(command="menu", description="فتح القائمة الرئيسية"),
    BotCommand(command="ai", description="المساعد الذكي رفيق مجلس القراء"),
    BotCommand(command="cancel", description="إلغاء العملية الحالية"),
    BotCommand(command="help", description="المساعدة"),
]


def create_bot() -> Bot:
    settings = get_settings()
    return Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def create_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(AppMiddleware())
    dp.callback_query.outer_middleware(ClearStateMiddleware())
    dp.include_router(build_root_router())
    return dp


_tunnel_watch_task: asyncio.Task | None = None


def _host_domain() -> str:
    """دومين المستضيف العام إن مُنح للخدمة (ثابت، ولا يحتاج نفقًا)."""
    return (os.getenv("RAILWAY_PUBLIC_DOMAIN") or "").strip()


async def _public_base_url(port: int) -> str | None:
    """دومين المستضيف إن وُجد، وإلا نفق مؤقت من داخل الخدمة."""
    domain = _host_domain()
    if domain:
        return f"https://{domain}"
    return await tunnel.start_public_tunnel(port)


async def start_exam_endpoint(bot: Bot, settings, port: int) -> None:
    """خدمة HTTP صغيرة لاستقبال نتائج الامتحان، بجانب الاستقبال العادي."""
    store = exam_results.ResultStore()
    token = exam_results.get_token()
    try:
        await exam_results.serve(bot, settings.owner_id, port, store=store, token=token)
    except Exception:  # noqa: BLE001 - فشل الخدمة لا يجوز أن يوقف البوت
        logger.exception("exam endpoint failed to start; polling continues")
        return
    base = await _public_base_url(port)
    if not base:
        logger.error("exam endpoint has no public url; results are stored on disk only")
        return
    # النفق قد يعلن رابطًا قبل أن يصبح قابلًا للوصول، فلا نعلن رابطًا ميتًا أبدًا
    if await tunnel.wait_reachable(base):
        logger.info("exam endpoint public base: %s", base)
        await relay.announce(base, tunnel.via() or "host")
        await _announce_endpoint(bot, settings, base, token)
    else:
        logger.error("exam endpoint not reachable at %s; not announcing it", base)
    global _tunnel_watch_task
    if _tunnel_watch_task is None or _tunnel_watch_task.done():
        _tunnel_watch_task = asyncio.create_task(
            _watch_tunnel(bot, settings, port), name="exam_tunnel_watch"
        )


async def _announce_endpoint(bot: Bot, settings, base: str, token: str = "") -> None:
    """رسالة واحدة للمالك بالرابط عند كل إقلاع أو نفق جديد، وبسرّ القراءة."""
    if settings.owner_id <= 0:
        return
    text = (
        "🔗 <b>رابط استقبال نتائج الامتحان</b>\n"
        f"<code>{base}/api/exam-result</code>\n\n"
        "هذا الرابط تُرسل إليه صفحة الامتحان نتيجة كل طالب. "
        "الرابط مؤقت ويتغيّر عند كل إعادة تشغيل، فاستخدم أحدث رسالة فقط."
    )
    if token:
        text += (
            "\n\n🔒 <b>لقراءة النتائج</b> — لا تشارك هذه الرسالة مع أحد:\n"
            f"<code>{base}/api/exam-results?since=0</code>\n"
            f"<code>{token}</code>"
        )
    for attempt in range(1, 4):
        try:
            await bot.send_message(settings.owner_id, text)
            logger.info("exam endpoint details sent to owner (attempt %s)", attempt)
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not report the exam endpoint url (attempt %s): %s", attempt, exc)
            await asyncio.sleep(3 * attempt)
    logger.error(
        "exam endpoint details never reached the owner; check OWNER_ID and that the owner started the bot"
    )


async def _watch_tunnel(bot: Bot, settings, port: int) -> None:
    """النفق المؤقت قد يسقط أو يظل غير قابل للوصول: نعيد تشغيله ونبلّغ بالرابط الجديد."""
    while True:
        await asyncio.sleep(45)
        domain = _host_domain()
        if domain:
            # دومين المستضيف ثابت: نتحقق من الوصول فقط، ولا نبدأ نفقًا أبدًا
            continue
        base = tunnel.public_url() or ""
        alive = tunnel.is_alive()
        healthy = alive and await tunnel.is_reachable(base)
        if healthy:
            continue
        logger.warning(
            "public tunnel unusable (alive=%s, reachable=%s); starting a new one",
            alive,
            healthy,
        )
        await tunnel.stop_tunnel()
        base = await tunnel.start_public_tunnel(port)
        if not base:
            continue
        if not await tunnel.wait_reachable(base):
            logger.error("new tunnel %s is still unreachable; will retry", base)
            continue
        await relay.announce(base, tunnel.via() or "host")
        await _announce_endpoint(bot, settings, base, exam_results.get_token())


async def on_startup(bot: Bot, background_tasks: list[asyncio.Task]) -> None:
    from bot.services.disk_cleanup import cleanup
    from bot.web.restore import apply_pending_restore

    try:
        cleanup()
    except Exception:  # noqa: BLE001 - التنظيف لا يمنع الإقلاع
        logger.exception("data dir cleanup failed")
    restored = apply_pending_restore()
    if restored.get("applied"):
        logger.warning("database restored from a staged backup: %s", restored)
    await init_db()
    session_factory = get_session_factory()
    async with session_factory() as session:
        counts = await seed_all(session)
    logger.info("Seed completed: %s", counts)
    from bot.services import exam_library

    async with session_factory() as session:
        added = await exam_library.seed_exams(session)
        await session.commit()
    if added:
        logger.info("exam library: %s exam(s) seeded", added)
    from bot.services import ads_service

    await ads_service.ensure_default(session)
    # بذرة المحافل الملتزمة في المستودع: تُدمج مع ما استُورد مباشرة، بلا وحدة تخزين
    from bot.services import mahafil_service

    # الإقلاع العادي لا يعيد إدخال البذرة ولا بناء الفهرس إن لم تتغيّر
    started = time.monotonic()
    seed_state = await mahafil_service.sync_seed(session)
    # بذرة قسم معاذ إن كانت ملتزمة في المستودع
    try:
        await mahafil_service.sync_muadh_seed(session)
    except Exception:  # noqa: BLE001 - بذرة معاذ لا تمنع الإقلاع
        logger.exception("Muadh seed merge failed")
    if seed_state["skipped"]:
        logger.info(
            "Mahafil seed unchanged (%s items): merge and index skipped in %.1fs",
            seed_state["total"],
            time.monotonic() - started,
        )
    else:
        logger.info(
            "Mahafil seed merged: %s · re-derived: %s · index: %s (%.1fs)",
            seed_state["merged"],
            seed_state["rederived"],
            seed_state["index"],
            time.monotonic() - started,
        )
    await session.commit()
    from bot.services import actions_service

    if actions_service.ffmpeg_ready():
        logger.info(
            "ffmpeg/ffprobe جاهزان: %s — ضغط التلاوات الطويلة يعمل.",
            actions_service.ffmpeg_version(),
        )
    else:
        logger.error(
            "ffmpeg/ffprobe غير مثبّتين في الصورة — التلاوات الأكبر من 45 ميجابايت ستفشل."
        )
    try:
        await bot.set_my_commands(COMMANDS)
    except Exception as exc:
        logger.warning("Failed to set bot commands: %s", exc)
    # استيراد الكتب التسعة في الخلفية: البوت يبدأ الرد فورًا، والأحاديث تصل تدريجيًا
    background_tasks.append(asyncio.create_task(ensure_hadith_library(session_factory), name="hadith_import"))
    background_tasks.append(asyncio.create_task(notification_loop(bot, session_factory), name="notifications"))
    background_tasks.append(asyncio.create_task(inspiration_loop(bot, session_factory), name="inspirations"))
    background_tasks.append(asyncio.create_task(broadcast_loop(bot, session_factory), name="broadcasts"))
    background_tasks.append(asyncio.create_task(channel_loop(bot, session_factory), name="channels"))
    from bot.scheduler.backups import backup_loop

    background_tasks.append(asyncio.create_task(backup_loop(bot), name="backups"))
    # استقبال النتائج في وضع الاستقبال العادي فقط: في وضع الويب هوك المنفذ محجوز
    if not get_settings().webhook_enabled:
        port = int(os.getenv("PORT") or get_settings().webhook_port)
        background_tasks.append(
            asyncio.create_task(
                start_exam_endpoint(bot, get_settings(), port), name="exam_endpoint"
            )
        )


async def on_shutdown(background_tasks: list[asyncio.Task]) -> None:
    for task in background_tasks:
        task.cancel()
    for task in background_tasks:
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    await close_db()


def _run_webhook(bot: Bot, dp: Dispatcher, background_tasks: list[asyncio.Task]) -> None:
    from aiohttp import web
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

    settings = get_settings()
    if not settings.webhook_base_url:
        raise RuntimeError("WEBHOOK_ENABLED=true يتطلب ضبط WEBHOOK_BASE_URL")

    async def _startup(app: web.Application):
        await on_startup(bot, background_tasks)
        await bot.set_webhook(
            url=f"{settings.webhook_base_url.rstrip('/')}{settings.webhook_path}",
            secret_token=settings.webhook_secret or None,
            allowed_updates=dp.resolve_used_update_types(),
        )

    async def _cleanup(app: web.Application):
        try:
            await bot.delete_webhook(drop_pending_updates=False)
        except Exception:
            pass
        await on_shutdown(background_tasks)
        await bot.session.close()

    app = web.Application()
    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)
    handler = SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=settings.webhook_secret or None,
    )
    handler.register(app, path=settings.webhook_path)
    setup_application(app, dp, bot=bot)
    web.run_app(app, host=settings.webhook_host, port=settings.webhook_port)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    if not settings.bot_token:
        print("ERROR: BOT_TOKEN is not set. Copy .env.example to .env and fill BOT_TOKEN from @BotFather.")
        sys.exit(1)
    if settings.owner_id <= 0:
        logger.warning("OWNER_ID is not set — owner panel will be unavailable to everyone.")

    bot = create_bot()
    dp = create_dispatcher()
    background_tasks: list[asyncio.Task] = []

    if settings.webhook_enabled:
        _run_webhook(bot, dp, background_tasks)
        return

    async def _polling_main() -> None:
        await on_startup(bot, background_tasks)
        try:
            await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
        finally:
            await on_shutdown(background_tasks)
            await bot.session.close()

    try:
        asyncio.run(_polling_main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped.")


if __name__ == "__main__":
    main()
