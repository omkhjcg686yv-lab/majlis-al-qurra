"""GET /api/events — أحداث حقيقية تُغذّي إشعارات التطبيق.

المحتوى عام: عناوين امتحانات جديدة وأعداد نتائج مجمّعة. لا أسماء ولا أرقام
ولا أسرار ولا توكن — أي حد يفتح اللينك ياخد نفس الرد. والحدّ لكل عنوان يمنع
أن يتحول لمصدر ضغط على السيرفر.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from aiohttp import web

from bot.web.ai_assistant import PLATFORM_ORIGIN, _cors_headers
from bot.web.exam_results import RateLimiter

logger = logging.getLogger(__name__)

EVENTS_PATH = "/api/events"
IP_LIMIT = (60, 60)          # ٦٠ طلبًا في الدقيقة لكل عنوان
MAX_ITEMS = 8
EXAMS_SHOWN = 5
PLATFORM_URL = "https://omkhjcg686yv-lab.github.io/majlis-exam-50/majlis/"

SUBJECT_AR = {
    "arabic": "العربي",
    "english": "الإنجليزي",
    "math": "الرياضيات",
    "physics": "الفيزياء",
    "chemistry": "الكيمياء",
    "history": "التاريخ",
    "programming": "البرمجة",
}


def _json(payload: dict, status: int = 200, origin: str | None = None) -> web.Response:
    return web.json_response(payload, status=status, headers=_cors_headers(origin))


async def _exam_items(limit: int = EXAMS_SHOWN) -> list[dict]:
    """أحدث الامتحانات المنشورة — بلا أي بيانات طلاب."""
    from sqlalchemy import select

    from bot.database.db import get_session_factory
    from bot.database.models import Exam

    factory = get_session_factory()
    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(Exam)
                    .where(Exam.is_active.is_(True))
                    .order_by(Exam.created_at.desc(), Exam.id.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
    items = []
    for exam in rows:
        subject = SUBJECT_AR.get(exam.subject or "", exam.subject or "")
        parts = [subject] if subject else []
        if exam.questions:
            parts.append(f"{exam.questions} سؤال")
        if exam.minutes:
            parts.append(f"{exam.minutes} دقيقة")
        items.append(
            {
                "id": f"exam-{exam.id}",
                "title": f"امتحان جديد: {exam.title}",
                "body": " · ".join(parts) or "امتحان جديد على المنصة",
                "url": exam.url or PLATFORM_URL,
                "kind": "exam",
            }
        )
    return items


def _results_item(store) -> dict | None:
    """عدد النتايج في آخر ٢٤ ساعة — رقم مجمّع فقط."""
    try:
        rows = list(getattr(store, "_rows", []) or [])
    except Exception:  # noqa: BLE001
        return None
    if not rows:
        return None
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    recent = 0
    for row in rows:
        stamp = str(row.get("submitted_at") or "")
        try:
            when = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when >= since:
            recent += 1
    if not recent:
        return None
    return {
        "id": "results-24h",
        "title": "نتائج جديدة",
        "body": f"{recent} نتيجة وصلت في آخر ٢٤ ساعة",
        "url": PLATFORM_URL + "#/exams",
        "kind": "results",
    }


def build_events_app(app: web.Application | None = None, store=None) -> web.Application:
    app = app if app is not None else web.Application()
    limiter = RateLimiter(*IP_LIMIT)

    async def events(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        peer = (
            request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            or request.remote
            or "unknown"
        )
        if not limiter.allow(peer):
            return _json({"ok": False, "error": "busy"}, 429, origin)

        items: list[dict] = []
        try:
            items.extend(await _exam_items())
        except Exception:  # noqa: BLE001 - الأحداث إضافة، وفشلها لا يمنع الرد
            logger.debug("exam events unavailable", exc_info=True)

        if store is not None:
            extra = _results_item(store)
            if extra:
                items.insert(0, extra)

        return _json(
            {
                "ok": True,
                "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "items": items[:MAX_ITEMS],
            },
            200,
            origin,
        )

    async def events_options(request: web.Request) -> web.Response:
        return _json({}, 204, request.headers.get("Origin"))

    app.router.add_route("OPTIONS", EVENTS_PATH, events_options)
    app.router.add_get(EVENTS_PATH, events)
    return app


def add_events_routes(app: web.Application, store=None) -> None:
    build_events_app(app, store=store)
