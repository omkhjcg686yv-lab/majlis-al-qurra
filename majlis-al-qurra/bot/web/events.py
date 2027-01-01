"""GET /api/events — أحداث حقيقية تُغذّي إشعارات التطبيق.

المحتوى عام: عناوين امتحانات جديدة وأعداد نتائج مجمّعة. لا أسماء ولا أرقام
ولا أسرار ولا توكن — أي حد يفتح اللينك ياخد نفس الرد. والحدّ لكل عنوان يمنع
أن يتحول لمصدر ضغط على السيرفر.
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from aiohttp import web

from bot.web.ai_assistant import PLATFORM_ORIGIN, _cors_headers
from bot.web.exam_results import RateLimiter

logger = logging.getLogger(__name__)

EVENTS_PATH = "/api/events"
IP_LIMIT = (60, 60)          # ٦٠ طلبًا في الدقيقة لكل عنوان
MAX_ITEMS = 8
EXAMS_SHOWN = 5
MAX_DAILY = 3                # أقصى أحداث «محتوى» في اليوم (الأذان مستثنى)
QUIET_START = 0              # ١٢ بالليل
QUIET_END = 5                # ٥ الفجر — الأذان مستثنى من الهدوء
ADHAN_LEAD_MIN = 10          # الإشعار قبل الصلاة بـ١٠ دقايق
ADHAN_WINDOW_MIN = 45        # يُعرض في الرد لمدة ٤٥ دقيقة بعد وقته (الخدمة تصحى كل ١٥)
WIRD_WINDOW_HOURS = 4        # ورد اليوم يظهر ٤ ساعات بعد وقته
CAIRO = ZoneInfo("Africa/Cairo")
CAIRO_LAT, CAIRO_LNG = 30.0444, 31.2357
# المسارات الحقيقية في المنصة (app.js). أي رابط بره دي بيفتح الرئيسية.
COMPETITIONS_ROUTE = "#/competitions"
WIRD_ROUTE = "#/quran"
ADHAN_ROUTE = "#/worship"
KNOWN_ROUTES = {
    "#/home", "#/quran", "#/library", "#/majalis", "#/account", "#/ilm",
    "#/worship", "#/ai", "#/prayer", "#/radio", "#/notifs", "#/chat",
    "#/adhkar", "#/competitions",
}
PRAYER_AR = {
    "fajr": "الفجر",
    "dhuhr": "الظهر",
    "asr": "العصر",
    "maghrib": "المغرب",
    "isha": "العشاء",
}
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
        created = getattr(exam, "created_at", None)
        if isinstance(created, datetime):
            stamp = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
        else:
            stamp = datetime.now(timezone.utc)
        items.append(
            {
                "id": f"exam-{exam.id}",
                "title": f"امتحان جديد: {exam.title}",
                "body": " · ".join(parts) or "امتحان جديد على المنصة",
                "url": COMPETITIONS_ROUTE,
                "kind": "exam",
                "ts": _iso(stamp),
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
        "url": COMPETITIONS_ROUTE,
        "kind": "results",
        "ts": _iso(datetime.now(timezone.utc)),
    }



# ── مواقيت الصلاة: حساب محلي بطريقة الهيئة المصرية العامة للمساحة ──────────
# نفس أرقام المنصة (fajr 19.5، isha 17.5، الظهر +١) عشان الإشعارات تطابق
# اللي المستخدم شايفه في عالم العبادة. لا اتصال بأي خدمة خارجية.

_D2R = math.pi / 180.0
_R2D = 180.0 / math.pi


def _fix_angle(a: float) -> float:
    return a - 360.0 * math.floor(a / 360.0)


def _sin(a: float) -> float:
    return math.sin(a * _D2R)


def _cos(a: float) -> float:
    return math.cos(a * _D2R)


def _tan(a: float) -> float:
    return math.tan(a * _D2R)


def _asin(x: float) -> float:
    return math.asin(max(-1.0, min(1.0, x))) * _R2D


def _acos(x: float) -> float:
    return math.acos(max(-1.0, min(1.0, x))) * _R2D


def _atan2(y: float, x: float) -> float:
    return math.atan2(y, x) * _R2D


def _julian_day(year: int, month: int, day: int) -> float:
    if month <= 2:
        year -= 1
        month += 12
    a = math.floor(year / 100)
    b = 2 - a + math.floor(a / 4)
    return (
        math.floor(365.25 * (year + 4716))
        + math.floor(30.6001 * (month + 1))
        + day
        + b
        - 1524.5
    )


def _sun_position(jd: float) -> tuple[float, float]:
    d = jd - 2451545.0
    g = _fix_angle(357.529 + 0.98560028 * d)
    q = _fix_angle(280.459 + 0.98564736 * d)
    l = _fix_angle(q + 1.915 * _sin(g) + 0.020 * _sin(2 * g))
    e = 23.439 - 0.00000036 * d
    ra = _fix_angle(_atan2(_cos(e) * _sin(l), _cos(l))) / 15.0
    decl = _asin(_sin(e) * _sin(l))
    eqt = q / 15.0 - ra
    if eqt > 12:
        eqt -= 24
    if eqt < -12:
        eqt += 24
    return decl, eqt


def _hour_angle(angle: float, lat: float, decl: float) -> float | None:
    c = (_sin(angle) - _sin(lat) * _sin(decl)) / (_cos(lat) * _cos(decl))
    if c > 1 or c < -1:
        return None
    return _acos(c) / 15.0


def prayer_times(day: date, lat: float = CAIRO_LAT, lng: float = CAIRO_LNG) -> dict[str, datetime]:
    """مواقيت اليوم (UTC) للقاهرة — فجر ١٩٫٥، عشاء ١٧٫٥، ظهر +١ دقيقة."""
    jd = _julian_day(day.year, day.month, day.day)
    decl, eqt = _sun_position(jd)
    noon = 12.0 - lng / 15.0 - eqt
    base = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)

    def at(hours: float, extra_minutes: float = 0.0) -> datetime:
        return base + timedelta(hours=hours, minutes=extra_minutes)

    sunrise_h = _hour_angle(-0.833, lat, decl)
    maghrib_h = _hour_angle(-0.833, lat, decl)
    fajr_h = _hour_angle(-19.5, lat, decl)
    isha_h = _hour_angle(-17.5, lat, decl)
    asr_angle = math.atan(1.0 / (1.0 + _tan(abs(lat - decl)))) * _R2D
    asr_h = _hour_angle(asr_angle, lat, decl)

    if sunrise_h is None or maghrib_h is None:
        sunrise_h = noon - 6.0
        maghrib_h = noon + 6.0
    night = 24.0 - (maghrib_h - sunrise_h)
    if fajr_h is None:
        fajr_h = sunrise_h - night / 2.0
    if isha_h is None:
        isha_h = maghrib_h + night / 2.0
    if asr_h is None:
        asr_h = maghrib_h - 1.0

    return {
        "fajr": at(noon - fajr_h),
        "dhuhr": at(noon, 1.0),
        "asr": at(noon + asr_h),
        "maghrib": at(noon + maghrib_h),
        "isha": at(noon + isha_h),
    }


def _cairo(ts: datetime) -> datetime:
    return ts.astimezone(CAIRO)


def _iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat(timespec="seconds")


def _in_quiet_hours(ts: datetime) -> bool:
    local = _cairo(ts)
    return QUIET_START <= local.hour < QUIET_END


def _adhan_items(now: datetime) -> list[dict]:
    """إشعار لكل صلاة قبلها ١٠ دقايق — يظهر في الرد لمدة ADHAN_WINDOW_MIN."""
    today = _cairo(now).date()
    items: list[dict] = []
    for day in (today, today + timedelta(days=1)):
        try:
            times = prayer_times(day)
        except Exception:  # noqa: BLE001 - الحساب إضافة، وفشله لا يمنع الرد
            logger.debug("prayer times failed", exc_info=True)
            return items
        for key, when in times.items():
            fire = when - timedelta(minutes=ADHAN_LEAD_MIN)
            if fire <= now <= fire + timedelta(minutes=ADHAN_WINDOW_MIN):
                local = _cairo(when)
                items.append(
                    {
                        "id": f"adhan-{key}-{day.isoformat()}",
                        "title": f"قرب وقت صلاة {PRAYER_AR.get(key, key)}",
                        "body": f"باقي {ADHAN_LEAD_MIN} دقايق لصلاة {PRAYER_AR.get(key, key)} — "
                        f"{local.strftime('%H:%M')} بتوقيت القاهرة",
                        "url": ADHAN_ROUTE,
                        "kind": "adhan",
                        "ts": _iso(fire),
                    }
                )
    return items


def _wird_item(now: datetime) -> dict | None:
    """ورد اليوم مرة واحدة بعد الفجر."""
    day = _cairo(now).date()
    try:
        fajr = prayer_times(day)["fajr"]
    except Exception:  # noqa: BLE001
        logger.debug("wird time failed", exc_info=True)
        return None
    fire = fajr + timedelta(minutes=30)
    if not (fire <= now <= fire + timedelta(hours=WIRD_WINDOW_HOURS)):
        return None
    return {
        "id": f"wird-{day.isoformat()}",
        "title": "ورد اليوم",
        "body": "وردك النهاردة جاهز — ٢٠ آية تبدأ بيها يومك",
        "url": WIRD_ROUTE,
        "kind": "wird",
        "ts": _iso(fire),
    }


def _parse_since(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("invalid_since") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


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

        try:
            since = _parse_since(request.query.get("since"))
        except ValueError:
            return _json({"ok": False, "error": "invalid_since"}, 400, origin)

        now = datetime.now(timezone.utc)

        content: list[dict] = []
        try:
            content.extend(await _exam_items())
        except Exception:  # noqa: BLE001 - الأحداث إضافة، وفشلها لا يمنع الرد
            logger.debug("exam events unavailable", exc_info=True)

        if store is not None:
            extra = _results_item(store)
            if extra:
                content.insert(0, extra)

        wird = _wird_item(now)
        if wird:
            content.insert(0, wird)

        # هدوء الليل على المحتوى وحده (الأذان مستثنى)، وبعدها سقف اليوم
        stamp_now = _iso(now)
        for item in content:
            item.setdefault("ts", stamp_now)
        content = [
            item
            for item in content
            if not _in_quiet_hours(datetime.fromisoformat(item["ts"]))
        ]
        content.sort(key=lambda item: item["ts"], reverse=True)
        content = content[:MAX_DAILY]

        items = _adhan_items(now) + content
        items.sort(key=lambda item: item["ts"], reverse=True)
        items = items[:MAX_ITEMS]

        if since is not None:
            items = [item for item in items if datetime.fromisoformat(item["ts"]) > since]

        return _json(
            {
                "ok": True,
                "updated": now.isoformat(timespec="seconds"),
                "since": _iso(since) if since is not None else None,
                "items": items,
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
