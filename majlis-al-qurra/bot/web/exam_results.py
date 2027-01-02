"""استقبال نتائج الامتحان من صفحة تُفتح على جهاز الطالب، وقراءتها بمؤشر.

الصفحة ملف محلي، فالمصدر مجهول ولا كوكيز ولا اعتماد: نسمح بأي أصل، ونحدّ
الطلبات لكل هاتف ولكل عنوان، ونتحقق من الحقول قبل أي حفظ.

النتيجة تُحفظ على القرص وتُقرأ لاحقًا من /api/exam-results بسرّ في الترويسة،
فلا يعتمد قبول التسليم على أي إرسال تيليجرام: نجاح الحفظ هو النجاح.
"""
from __future__ import annotations

import logging
import re
import secrets
import time
from collections import deque
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiohttp import web

from bot.web.store import ResultStore, get_token

logger = logging.getLogger(__name__)

MAX_BODY = 4096
IMPORT_MAX_BODY = 1024 * 1024
MAX_IMPORT_ROWS = 2000
PHONE_RE = re.compile(r"^\+?[0-9]{8,15}$")
EXAM_RE = re.compile(r"^[A-Za-z0-9_\-\u0600-\u06FF]{1,40}$")
NAME_MAX = 60

# (عدد الطلبات، النافذة بالثواني)
PHONE_LIMIT = (3, 600)
IP_LIMIT = (30, 3600)

DEFAULT_LIMIT = 200
MAX_LIMIT = 500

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


def validate(payload, allow_empty_exam: bool = False) -> tuple[dict | None, str]:
    """يعيد (بيانات نظيفة) أو (None، سبب رفض عام لا يكشف تفاصيل داخلية)."""
    if not isinstance(payload, dict):
        return None, "invalid"
    name = _text(payload.get("name"), NAME_MAX)
    phone = _text(payload.get("phone"), 20).replace(" ", "").replace("-", "")
    raw_exam = payload.get("exam")
    if isinstance(raw_exam, str) and len(raw_exam.strip()) > 40:
        return None, "invalid"
    exam = _text(raw_exam, 40)
    if not exam and not allow_empty_exam:
        exam = "exam"
    if len(name) < 2:
        return None, "invalid"
    if not PHONE_RE.match(phone):
        return None, "invalid"
    if exam and not EXAM_RE.match(exam):
        return None, "invalid"
    try:
        score = int(payload.get("score"))
        total = int(payload.get("total"))
    except (TypeError, ValueError):
        return None, "invalid"
    if total <= 0 or total > 500 or score < 0 or score > total:
        return None, "invalid"
    return {"name": name, "phone": phone, "exam": exam, "score": score, "total": total}, ""


def _tz(tz_name: str = "Africa/Cairo") -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Africa/Cairo")


def _stamp(tz_name: str = "Africa/Cairo") -> str:
    return datetime.now(_tz(tz_name)).isoformat(timespec="seconds")


def _clean_stamp(raw, tz_name: str = "Africa/Cairo") -> str:
    """تاريخ التسليم الأصلي إن كان صالحًا، وإلا وقت الاستيراد.

    الاستيراد يجب أن يحفظ وقت وصول النتيجة الحقيقي، لا وقت إعادة إدخالها،
    وإلا اختلّ ترتيب الشهادات ومقارنة الأعلى.
    """
    text = str(raw or "").strip()
    if text:
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            moment = None
        if moment is not None:
            tz = _tz(tz_name)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=tz)
            return moment.astimezone(tz).isoformat(timespec="seconds")
    return _stamp(tz_name)


def _parse_cursor(raw: str) -> tuple[int, str]:
    """المؤشر: رقم صحيح (معرّف) أو وقت ISO. يعيد (معرّف، وقت) وأحدهما فقط فعّال."""
    raw = (raw or "").strip()
    if not raw:
        return 0, ""
    if raw.isdigit():
        return int(raw), ""
    return 0, raw


def _bearer_ok(request: web.Request, token: str) -> bool:
    header = request.headers.get("Authorization", "")
    prefix = "bearer "
    if not header.lower().startswith(prefix):
        return False
    supplied = header[len(prefix):].strip()
    return secrets.compare_digest(supplied, token)


async def _archive_body(request: web.Request) -> bytes:
    """جسم الحزمة: zip خام، أو multipart بأول ملف فيه. غير كده يُرفض بوضوح."""
    ctype = (request.headers.get("Content-Type") or "").lower()
    if ctype.startswith("multipart/"):
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None:
                return b""
            if part.filename:
                return await part.read()
    return await request.read()


def build_app(
    bot,
    owner_id: int,
    tz_name: str = "Africa/Cairo",
    store: ResultStore | None = None,
    token: str | None = None,
) -> web.Application:
    # سقف الطلب يكفي حزمة استرجاع كاملة (قاعدة ٦٠ ميجا داخل zip صغير)
    app = web.Application(client_max_size=32 * 1024 * 1024)
    phone_limiter = RateLimiter(*PHONE_LIMIT)
    ip_limiter = RateLimiter(*IP_LIMIT)
    results = store if store is not None else ResultStore()
    read_token = token or get_token()

    @web.middleware
    async def cors(request: web.Request, handler):
        # /api/ai و /api/community لهم CORS خاص بهم (نطاق المنصة وحده) فلا نضيف لهم «*» هنا
        from bot.web.ai_assistant import AI_PATH
        from bot.web.community import COMMUNITY_PREFIX

        if request.path == AI_PATH or request.path.startswith(COMMUNITY_PREFIX):
            try:
                return await handler(request)
            except web.HTTPException as exc:
                return exc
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
        body = {"ok": True}
        try:
            from bot.scheduler.backups import status as backup_status

            body["backup"] = backup_status()
        except Exception:  # noqa: BLE001 - الحالة إضافة، وفشلها لا يخفي صحة الخدمة
            logger.debug("backup status unavailable", exc_info=True)
        return web.json_response(body)

    async def submit(request: web.Request) -> web.Response:
        if request.content_length and request.content_length > MAX_BODY:
            return web.json_response({"ok": False, "error": "invalid"}, status=413)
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
            await results.add(data, _stamp(tz_name))
        except Exception:  # noqa: BLE001
            logger.exception("exam result could not be stored")
            return web.json_response({"ok": False, "error": "unavailable"}, status=503)
        return web.json_response({"ok": True})

    async def read_results(request: web.Request) -> web.Response:
        if not _bearer_ok(request, read_token):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        cursor_id, cursor_time = _parse_cursor(request.query.get("since", ""))
        try:
            limit = int(request.query.get("limit", DEFAULT_LIMIT))
        except (TypeError, ValueError):
            limit = DEFAULT_LIMIT
        limit = max(1, min(limit, MAX_LIMIT))
        rows = (
            results.rows_after_time(cursor_time, limit)
            if cursor_time
            else results.rows_since(cursor_id, limit)
        )
        next_cursor = rows[-1]["id"] if rows else cursor_id
        return web.json_response(
            {
                "ok": True,
                "rows": rows,
                "count": len(rows),
                "next_cursor": next_cursor,
                "has_more": len(rows) >= limit,
            }
        )

    app.router.add_get("/health", health)
    app.router.add_route("OPTIONS", "/api/exam-result", submit)
    app.router.add_post("/api/exam-result", submit)
    app.router.add_get("/api/exam-results", read_results)

    async def download_backup(request: web.Request) -> web.StreamResponse:
        """حزمة كاملة (قاعدة البيانات + النتايج) لمن يحمل سرّ القراءة نفسه."""
        if not _bearer_ok(request, read_token):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        from bot.services.db_backup import create_archive

        try:
            path = await create_archive()
        except Exception:  # noqa: BLE001
            logger.exception("backup archive could not be built")
            return web.json_response({"ok": False, "error": "unavailable"}, status=503)
        return web.FileResponse(
            path,
            headers={
                "Content-Disposition": f'attachment; filename="{path.name}"',
                "Cache-Control": "no-store",
            },
        )

    app.router.add_get("/api/backup", download_backup)

    async def import_results(request: web.Request) -> web.Response:
        """إرجاع نتايج محفوظة بعد deploy. نفس سرّ القراءة، وبلا تكرار."""
        if not _bearer_ok(request, read_token):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "invalid"}, status=400)
        rows = payload.get("rows") if isinstance(payload, dict) else payload
        if not isinstance(rows, list) or not rows or len(rows) > MAX_IMPORT_ROWS:
            return web.json_response({"ok": False, "error": "invalid"}, status=400)
        clean: list[dict] = []
        for item in rows:
            data, reason = validate(item, allow_empty_exam=True)
            if data is None:
                return web.json_response({"ok": False, "error": "invalid", "reason": reason}, status=400)
            data["submitted_at"] = _clean_stamp(item.get("submitted_at"), tz_name)
            clean.append(data)
        imported, updated, skipped = await results.import_rows(clean)
        logger.info(
            "exam results imported: %s added, %s updated, %s skipped", imported, updated, skipped
        )
        return web.json_response(
            {"ok": True, "imported": imported, "updated": updated, "skipped": skipped}
        )

    app.router.add_post("/api/exam-results/import", import_results)

    async def delete_result(request: web.Request) -> web.Response:
        """حذف صف نتيجة بالمعرّف — بنفس سرّ القراءة، والحذف يُكتب على القرص."""
        if not _bearer_ok(request, read_token):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        raw_id = request.match_info.get("row_id", "")
        try:
            row_id = int(raw_id)
        except (TypeError, ValueError):
            return web.json_response(
                {"ok": False, "error": "invalid_id", "message": "المعرّف لازم يكون رقمًا."},
                status=400,
            )
        if row_id < 1:
            return web.json_response(
                {"ok": False, "error": "invalid_id", "message": "المعرّف لازم يكون أكبر من صفر."},
                status=400,
            )
        try:
            removed = await results.delete(row_id)
        except Exception:  # noqa: BLE001
            logger.exception("exam result could not be deleted")
            return web.json_response({"ok": False, "error": "unavailable"}, status=503)
        if not removed:
            return web.json_response(
                {"ok": False, "error": "not_found", "message": f"مفيش صف بالمعرّف {row_id}."},
                status=404,
            )
        logger.info("exam result %s deleted", row_id)
        return web.json_response({"ok": True, "deleted": row_id})

    app.router.add_delete("/api/exam-results/{row_id}", delete_result)

    async def stage_restore(request: web.Request) -> web.Response:
        """يستقبل حزمة نسخة احتياطية ويخزّنها للتطبيق عند الإقلاع التالي.

        لا نستبدل قاعدة البيانات والقاعدة مفتوحة: التطبيق يحتاج restart، ولهذا
        الرد يقول staged لا applied.
        """
        from bot.web import restore

        if not _bearer_ok(request, read_token):
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        if request.content_length and request.content_length > restore.MAX_ARCHIVE_BYTES:
            return web.json_response({"ok": False, "error": "too_large"}, status=413)
        try:
            body = await _archive_body(request)
        except web.HTTPRequestEntityTooLarge:
            return web.json_response({"ok": False, "error": "too_large"}, status=413)
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "invalid"}, status=400)
        if not body:
            return web.json_response(
                {"ok": False, "error": "invalid", "reason": "empty body"}, status=400
            )
        force = request.query.get("force") in {"1", "true", "yes"}
        try:
            summary = restore.stage(body, force=force)
        except FileExistsError:
            return web.json_response({"ok": False, "error": "already_staged"}, status=409)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": "invalid", "reason": str(exc)}, status=400)
        except Exception:  # noqa: BLE001
            logger.exception("restore staging failed")
            return web.json_response({"ok": False, "error": "unavailable"}, status=503)
        return web.json_response({"ok": True, "staged": summary})

    app.router.add_post("/api/restore", stage_restore)

    from bot.web.ai_assistant import add_ai_routes
    from bot.web.community import add_community_routes
    from bot.web.events import add_events_routes
    from bot.web.push import add_push_routes

    add_ai_routes(app)
    add_events_routes(app, store=results)
    add_community_routes(app, admin_token=read_token)
    # وحدة المجالس الإضافية (ردود/تفاعلات/حضور): تسجيلها اختياري، وفشلها لا يوقف
    # الخدمة ولا البوت — الروتس الجديدة ترجع 404 والواجهة تقفل الميزات.
    try:
        from bot.web.community_extras import add_community_extras_routes

        add_community_extras_routes(app, admin_token=read_token)
    except Exception:  # noqa: BLE001 - ميزة إضافية لا تُسقط خدمة قائمة
        logger.exception("community extras module failed to register")
    add_push_routes(app, admin_token=read_token)
    return app


async def serve(
    bot,
    owner_id: int,
    port: int,
    tz_name: str = "Africa/Cairo",
    store: ResultStore | None = None,
    token: str | None = None,
) -> None:
    """يشغّل الخدمة بجانب البوت؛ فشلها لا يوقف الاستقبال في تيليجرام."""
    app = build_app(bot, owner_id, tz_name, store=store, token=token)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("exam result endpoint listening on :%s", port)
