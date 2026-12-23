"""مواقيت الصلاة والتقويم الهجري والقبلة عبر Aladhan API (مجاني وموثوق)."""
from __future__ import annotations

import math
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from bot.services.http import HttpError, get_json

ALADHAN_API = "https://api.aladhan.com/v1"

PRAYER_LABELS: dict[str, str] = {
    "Fajr": "الفجر",
    "Sunrise": "الشروق",
    "Dhuhr": "الظهر",
    "Asr": "العصر",
    "Maghrib": "المغرب",
    "Isha": "العشاء",
}

CALC_METHODS: dict[int, str] = {
    2: "الجمعية الإسلامية بأمريكا الشمالية (ISNA)",
    3: "رابطة العالم الإسلامي",
    4: "جامعة أم القرى — مكة المكرمة",
    5: "الهيئة المصرية العامة للمساحة",
    8: "جامعة العلوم الإسلامية — كراتشي",
    9: "الكويت",
    10: "قطر",
    13: "ديوان الأوقاف — تركيا",
    16: "دبي",
}

_cache: dict[tuple[str, str, int, int], tuple[float, dict]] = {}
_CACHE_TTL = 1800
GEOCODE_API = "https://geocoding-api.open-meteo.com/v1/search"


async def geocode_city(city: str, country: str = "") -> dict | None:
    """إيجاد إحداثيات المدينة عبر Open-Meteo (يعيد lat/lon/timezone)."""
    try:
        data = await get_json(
            GEOCODE_API,
            params={"name": city, "count": 5, "language": "ar", "format": "json"},
        )
    except HttpError:
        return None
    results = data.get("results") or []
    if not results:
        return None
    cc = (country or "").strip().upper()
    chosen = next((r for r in results if (r.get("country_code") or "").upper() == cc), None)
    if chosen is None:
        chosen = next((r for r in results if (r.get("country") or "").upper() == cc), None)
    if chosen is None:
        chosen = results[0]
    lat, lon = chosen.get("latitude"), chosen.get("longitude")
    if lat is None or lon is None:
        return None
    return {
        "latitude": float(lat),
        "longitude": float(lon),
        "timezone": chosen.get("timezone"),
        "name": chosen.get("name", city),
    }


async def fetch_timings(city: str, country: str, method: int = 4, tz: str = "Asia/Riyadh") -> dict:
    """يرجع المواقيت + التاريخ الهجري + تاريخ اليوم."""
    today = datetime.now(ZoneInfo(tz)).strftime("%d-%m-%Y")
    key = (city, country.upper(), method, hash(today))
    cached = _cache.get(key)
    if cached and time.time() - cached[0] < _CACHE_TTL:
        return cached[1]

    data = await get_json(
        f"{ALADHAN_API}/timingsByCity/{today}",
        params={"city": city, "country": country, "method": method},
    )
    if data.get("code") != 200:
        raise HttpError("لم أجد المدينة. جرّب كتابة اسم المدينة بالإنجليزية أو اختر مدينة أخرى.")
    payload = data["data"]
    # تنظيف قيم مثل "04:23 (EET)"
    timings: dict[str, str] = {}
    for k, v in (payload.get("timings") or {}).items():
        if k in PRAYER_LABELS:
            timings[k] = str(v).split(" ")[0]
    hijri = payload.get("date", {}).get("hijri", {})
    gregorian = payload.get("date", {}).get("gregorian", {})
    meta = payload.get("meta", {}) or {}
    # إحداثيات meta.latitude/longitude في Aladhan قد تكون غير دقيقة؛
    # meta.method.location تحمل إحداثيات الموقع المعتمد للحساب.
    loc = (meta.get("method") or {}).get("location") or {}
    latitude = loc.get("latitude")
    longitude = loc.get("longitude")
    result = {
        "timings": timings,
        "hijri": {
            "day": hijri.get("day", ""),
            "month_ar": (hijri.get("month") or {}).get("ar", ""),
            "year": hijri.get("year", ""),
        },
        "gregorian": gregorian.get("readable", ""),
        "timezone": meta.get("timezone", tz),
        "latitude": latitude,
        "longitude": longitude,
        "today": today,
    }
    _cache[key] = (time.time(), result)
    return result


def next_prayer(timings: dict[str, str], tz: str) -> tuple[str, str, str] | None:
    """يرجع (اسم الصلاة، وقتها، الوقت المتبقي) للصلاة التالية."""
    now = datetime.now(ZoneInfo(tz))
    ordered = ["Fajr", "Dhuhr", "Asr", "Maghrib", "Isha"]
    candidates: list[tuple[datetime, str, str]] = []
    for key in ordered:
        raw = timings.get(key)
        if not raw:
            continue
        hh, mm = map(int, raw.split(":")[:2])
        dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if dt <= now:
            dt += timedelta(days=1)
        candidates.append((dt, key, raw))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    dt, key, raw = candidates[0]
    delta = dt - now
    total_minutes = int(delta.total_seconds() // 60)
    hours, minutes = divmod(total_minutes, 60)
    if hours:
        remaining = f"{hours} ساعة و{minutes} دقيقة"
    else:
        remaining = f"{minutes} دقيقة"
    return PRAYER_LABELS[key], raw, remaining


async def fetch_qibla(latitude: float, longitude: float) -> float:
    data = await get_json(f"{ALADHAN_API}/qibla/{latitude}/{longitude}")
    direction = data.get("data", {}).get("direction")
    if direction is None:
        raise HttpError("تعذّر حساب اتجاه القبلة.")
    return float(direction)


def qibla_description(degrees: float) -> str:
    """وصف اتجاه القبلة بالدرجات والاتجاه الجغرافي."""
    degrees = degrees % 360
    directions = [
        (0, "الشمال"), (45, "الشمال الشرقي"), (90, "الشرق"), (135, "الجنوب الشرقي"),
        (180, "الجنوب"), (225, "الجنوب الغربي"), (270, "الغرب"), (315, "الشمال الغربي"),
    ]
    nearest = min(directions, key=lambda d: min(abs(d[0] - degrees), 360 - abs(d[0] - degrees)))
    return f"{degrees:.1f}° من الشمال (باتجاه {nearest[1]})"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


async def fetch_timings_by_coords(
    latitude: float,
    longitude: float,
    method: int = 4,
    tz: str = "UTC",
) -> dict:
    """مواقيت الصلاة بالإحداثيات مباشرة (بعد إرسال المستخدم موقعه)."""
    today = datetime.now(ZoneInfo(tz)).strftime("%d-%m-%Y")
    data = await get_json(
        f"{ALADHAN_API}/timings/{today}",
        params={"latitude": latitude, "longitude": longitude, "method": method},
    )
    if data.get("code") != 200:
        raise HttpError("تعذّر جلب مواقيت الصلاة لهذا الموقع.")
    payload = data["data"]
    timings: dict[str, str] = {}
    for k, v in (payload.get("timings") or {}).items():
        if k in PRAYER_LABELS:
            timings[k] = str(v).split(" ")[0]
    hijri = payload.get("date", {}).get("hijri", {})
    gregorian = payload.get("date", {}).get("gregorian", {})
    meta = payload.get("meta", {}) or {}
    return {
        "timings": timings,
        "hijri": {
            "day": hijri.get("day", ""),
            "month_ar": (hijri.get("month") or {}).get("ar", ""),
            "year": hijri.get("year", ""),
        },
        "gregorian": gregorian.get("readable", ""),
        "timezone": meta.get("timezone", tz),
        "latitude": latitude,
        "longitude": longitude,
        "today": today,
    }


async def reverse_geocode(latitude: float, longitude: float) -> dict:
    """اسم المدينة والدولة من الإحداثيات عبر BigDataCloud (مجاني بلا مفتاح)."""
    try:
        data = await get_json(
            "https://api.bigdatacloud.net/data/reverse-geocode-client",
            params={
                "latitude": latitude,
                "longitude": longitude,
                "localityLanguage": "ar",
            },
        )
    except HttpError:
        return {"city": "موقعي", "country": "", "country_name": ""}
    city = (
        data.get("city")
        or data.get("locality")
        or data.get("principalSubdivision")
        or "موقعي"
    )
    return {
        "city": city,
        "country": data.get("countryCode") or "",
        "country_name": data.get("countryName") or "",
    }


def _parse_calendar_day(entry: dict) -> dict:
    timings: dict[str, str] = {}
    for k, v in (entry.get("timings") or {}).items():
        if k in PRAYER_LABELS:
            timings[k] = str(v).split(" ")[0]
    date_block = entry.get("date") or {}
    hijri = date_block.get("hijri") or {}
    gregorian = date_block.get("gregorian") or {}
    gmonth = (gregorian.get("month") or {}).get("en", "")
    readable = (
        date_block.get("readable")
        or gregorian.get("readable")
        or f"{gregorian.get('day', '')} {gmonth} {gregorian.get('year', '')}".strip()
    )
    return {
        "gregorian": gregorian.get("date", ""),
        "readable": readable,
        "hijri": f"{hijri.get('day', '')} {(hijri.get('month') or {}).get('ar', '')} {hijri.get('year', '')}",
        "timings": timings,
    }


async def fetch_calendar(
    latitude: float,
    longitude: float,
    method: int = 4,
    tz: str = "UTC",
    days: int = 7,
) -> list[dict]:
    """مواقيت الصلاة لعدة أيام قادمة من تقويم Aladhan."""
    now = datetime.now(ZoneInfo(tz))
    data = await get_json(
        f"{ALADHAN_API}/calendar/{now.year}/{now.month}",
        params={
            "latitude": latitude,
            "longitude": longitude,
            "method": method,
            "annual": "false",
        },
    )
    if data.get("code") != 200:
        raise HttpError("تعذّر جلب تقويم الصلاة حاليًا.")
    entries = data.get("data") or []
    parsed = [_parse_calendar_day(e) for e in entries]
    today_prefix = now.strftime("%d-%m-%Y")
    start = next((i for i, e in enumerate(parsed) if e["gregorian"] == today_prefix), 0)
    result = parsed[start:start + days]
    if len(result) < days:
        # نهاية الشهر: نجلب أول أيام الشهر التالي لإكمال العدد
        next_month = (now.replace(day=28) + timedelta(days=4)).replace(day=1)
        try:
            more = await get_json(
                f"{ALADHAN_API}/calendar/{next_month.year}/{next_month.month}",
                params={
                    "latitude": latitude,
                    "longitude": longitude,
                    "method": method,
                    "annual": "false",
                },
            )
            parsed_more = [_parse_calendar_day(e) for e in (more.get("data") or [])]
            result.extend(parsed_more[: days - len(result)])
        except HttpError:
            pass
    return result


async def fetch_hijri_today(tz: str = "UTC") -> dict:
    """التاريخ الهجري والميلادي لليوم عبر Aladhan gToH."""
    today = datetime.now(ZoneInfo(tz)).strftime("%d-%m-%Y")
    data = await get_json(f"{ALADHAN_API}/gToH/{today}")
    if data.get("code") != 200:
        raise HttpError("تعذّر جلب التاريخ الهجري حاليًا.")
    payload = data["data"]
    hijri = payload.get("hijri") or {}
    gregorian = payload.get("gregorian") or {}
    return {
        "hijri_day": hijri.get("day", ""),
        "hijri_month": (hijri.get("month") or {}).get("ar", ""),
        "hijri_month_num": (hijri.get("month") or {}).get("number", ""),
        "hijri_year": hijri.get("year", ""),
        "weekday_ar": (hijri.get("weekday") or {}).get("ar", ""),
        "gregorian": (
            gregorian.get("readable")
            or f"{gregorian.get('day', '')} {(gregorian.get('month') or {}).get('en', '')} {gregorian.get('year', '')}".strip()
        ),
    }
