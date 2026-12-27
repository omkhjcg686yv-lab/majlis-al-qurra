"""استقبال نتائج الامتحان من صفحة تُفتح على جهاز الطالب.

الصفحة ملف محلي، فالمصدر مجهول ولا كوكيز ولا اعتماد: نسمح بأي أصل، ونحدّ
الطلبات لكل هاتف ولكل عنوان، ونتحقق من الحقول قبل أي إرسال. النتيجة تصل
للمالك كرسالة تيليجرام، فتبقى بعد أي إعادة نشر ولو فُرّغت القاعدة.
"""
from __future__ import annotations

import html
import logging
import re
import time
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiohttp import web

logger = logging.getLogger(__name__)

MAX_BODY = 4096
PHONE_RE = re.compile(r"^\+?[0-9]{8,15}$")
EXAM_RE = re.compile(r"^[A-Za-z0-9_\-\u0600-\u06FF]{1,40}$")
NAME_MAX = 60

# (عدد الطلبات، النافذة بالثواني)
PHONE_LIMIT = (3, 600)
IP_LIMIT = (30, 3600)

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "86400",
}


class RateLimiter:
    """حدّ بسيط في الذاكرة: يكفي لصدّ صفحة تُفتح أمام آلاف الطلاب."""

    def __init__(self, limit: int, window: int) -> None:
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        bucket = self._hits.setdefault(key, deque())
        while bucket and now - bucket[0] > self.window:
            bucket.popleft()
        if len(bucket) >= self.limit:
            return False
        bucket.append(now)
        return True


def _text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def validate(payload) -> tuple[dict | None, str]:
    """يعيد (بيانات نظيفة) أو (None، سبب رفض عام لا يكشف تفاصيل داخلية)."""
    if not isinstance(payload, dict):
        return None, "invalid"
    name = _text(payload.get("name"), NAME_MAX)
    phone = _text(payload.get("phone"), 20).replace(" ", "").replace("-", "")
    raw_exam = payload.get("exam")
    if isinstance(raw_exam, str) and len(raw_exam.strip()) > 40:
        return None, "invalid"
    exam = _text(raw_exam, 40) or "exam"
    if len(name) < 2:
        return None, "invalid"
    if not PHONE_RE.match(phone):
        return None, "invalid"
    if not EXAM_RE.match(exam):
        return None, "invalid"
    try:
        score = int(payload.get("score"))
        total = int(payload.get("total"))
    except (TypeError, ValueError):
        return None, "invalid"
    if total <= 0 or total > 500 or score < 0 or score > total:
        return None, "invalid"
    return {"name": name, "phone": phone, "exam": exam, "score": score, "total": total}, ""


def result_message(data: dict, tz_name: str = "Africa/Cairo") -> str:
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo("Africa/Cairo")
    stamp = datetime.now(tz).strftime("%Y-%m-%d %H:%M")
    return (
        "📝 <b>نتيجة امتحان جديدة</b>\n\n"
        f"الاسم: <b>{html.escape(data['name'])}</b>\n"
        f"الهاتف: <code>{html.escape(data['phone'])}</code>\n"
        f"الدرجة: <b>{data['score']} / {data['total']}</b>\n"
        f"الامتحان: <code>{html.escape(data['exam'])}</code>\n"
        f"الوقت: {stamp}"
    )


def build_app(bot, owner_id: int, tz_name: str = "Africa/Cairo") -> web.Application:
    app = web.Application(client_max_size=MAX_BODY)
    phone_limiter = RateLimiter(*PHONE_LIMIT)
    ip_limiter = RateLimiter(*IP_LIMIT)

    @web.middleware
    async def cors(request: web.Request, handler):
        if request.method == "OPTIONS":
            return web.Response(status=204, headers=CORS_HEADERS)
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            response = exc
        for key, value in CORS_HEADERS.items():
            response.headers[key] = value
        return response

    app.middlewares.append(cors)

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def submit(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "invalid"}, status=400)
        data, reason = validate(payload)
        if data is None:
            return web.json_response({"ok": False, "error": reason}, status=400)
        peer = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if not peer:
            peer = request.remote or "unknown"
        if not phone_limiter.allow(data["phone"]) or not ip_limiter.allow(peer):
            return web.json_response({"ok": False, "error": "busy"}, status=429)
        try:
            await bot.send_message(owner_id, result_message(data, tz_name))
        except Exception:  # noqa: BLE001
            logger.exception("exam result delivery failed")
            return web.json_response({"ok": False, "error": "unavailable"}, status=503)
        return web.json_response({"ok": True})

    app.router.add_get("/health", health)
    app.router.add_route("OPTIONS", "/api/exam-result", submit)
    app.router.add_post("/api/exam-result", submit)
    return app


async def serve(bot, owner_id: int, port: int, tz_name: str = "Africa/Cairo") -> None:
    """يشغّل الخدمة بجانب البوت؛ فشلها لا يوقف الاستقبال في تيليجرام."""
    app = build_app(bot, owner_id, tz_name)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("exam result endpoint listening on :%s", port)
