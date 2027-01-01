"""مساعد المنصة الذكي: نداء Gemini من السيرفر بمفتاحه، والصفحة لا ترى المفتاح أبدًا.

الصفحة على GitHub Pages ثابتة، فلا يمكن أن تحمل مفتاحًا. فالسيرفر هنا هو الوسيط:
يستقبل سؤالًا قصيرًا، يحدّ الطلبات لكل جلسة ولكل عنوان، ينادي Gemini بمهلة صارمة،
ويرجّع نصًا واحدًا. CORS مقصور على نطاق المنصة وحده، فأي صفحة أخرى لا تستطيع
استهلاك المفتاح.
"""
from __future__ import annotations

import logging
import re

import httpx
from aiohttp import web

from bot.config.settings import get_settings
from bot.web.exam_results import RateLimiter

logger = logging.getLogger(__name__)

AI_PATH = "/api/ai"
PLATFORM_ORIGIN = "https://omkhjcg686yv-lab.github.io"

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

QUESTION_MIN = 3
QUESTION_MAX = 600
SESSION_RE = re.compile(r"^[A-Za-z0-9_\-]{4,64}$")

# (عدد الطلبات، النافذة بالثواني) — سقف يمنع استهلاك المفتاح من صفحة واحدة
SESSION_LIMIT = (8, 60)
IP_LIMIT = (20, 60)

CALL_TIMEOUT = 25.0
MAX_OUTPUT_TOKENS = 700

SYSTEM_PROMPT = """أنت «رفيق مجلس القراء»، مساعد عربي داخل منصة «مجلس القراء» (قرآن وتلاوات وأذكار ومواقيت صلاة).
تحدث بالعربية الفصحى، باختصار وبلا حشو، وبأسلوب طبيعي مفيد.
لا تخترع آيات ولا أحاديث ولا تنسب نصًا إلى القرآن أو السنة إلا وأنت متأكد، واذكر السورة ورقم الآية عند الاستشهاد.
لا تُصدر فتاوى جازمة في المسائل الخلافية؛ اذكر اختلاف أهل العلم بإيجاز وأحِل إلى أهل العلم الموثوقين.
إن لم تتيقن من معلومة فقل ذلك بصراحة ولا تخمّن، ولا تدّعِ أنك إنسان."""

REFUSAL = "مش قادر أجاوب على السؤال ده دلوقتي. جرّب تسأل بصيغة تانية."


def _cors_headers(origin: str | None) -> dict[str, str]:
    """ترويسات CORS لنطاق المنصة وحده؛ أي أصل آخر لا يحصل على شيء."""
    if origin != PLATFORM_ORIGIN:
        return {}
    return {
        "Access-Control-Allow-Origin": PLATFORM_ORIGIN,
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
        "Access-Control-Max-Age": "86400",
        "Vary": "Origin",
    }


def _json(payload: dict, status: int = 200, origin: str | None = None) -> web.Response:
    return web.json_response(payload, status=status, headers=_cors_headers(origin))


def clean_question(value) -> str:
    """سؤال نظيف أو نص فارغ: نرفض التمرير الزائد والتحكم بالطول قبل أي نداء."""
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    if len(text) < QUESTION_MIN or len(text) > QUESTION_MAX:
        return ""
    return text


def clean_session(value, fallback: str) -> str:
    if isinstance(value, str) and SESSION_RE.match(value.strip()):
        return value.strip()
    return fallback


def peer_of(request: web.Request) -> str:
    peer = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return peer or request.remote or "unknown"


def _extract_text(data: dict) -> str:
    """نص الرد من صيغة Gemini، أو نص رفض مهذب عند الحجب."""
    candidates = data.get("candidates") if isinstance(data, dict) else None
    if not candidates:
        return ""
    parts = ((candidates[0] or {}).get("content") or {}).get("parts") or []
    chunks = [p.get("text", "") for p in parts if isinstance(p, dict)]
    return " ".join(" ".join(chunks).split()).strip()


async def ask_gemini(question: str, *, key: str, model: str) -> str:
    """نداء واحد إلى Gemini؛ يرفع httpx.HTTPError أو TimeoutException عند الفشل."""
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": question}]}],
        "generationConfig": {
            "temperature": 0.5,
            "maxOutputTokens": MAX_OUTPUT_TOKENS,
            "topP": 0.95,
        },
        "safetySettings": [
            {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_MEDIUM_AND_ABOVE"},
            {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_MEDIUM_AND_ABOVE"},
            {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_MEDIUM_AND_ABOVE"},
            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_MEDIUM_AND_ABOVE"},
        ],
    }
    async with httpx.AsyncClient(timeout=CALL_TIMEOUT) as client:
        resp = await client.post(
            GEMINI_URL.format(model=model),
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json=payload,
        )
        resp.raise_for_status()
        return _extract_text(resp.json())


def build_ai_app(app: web.Application | None = None) -> web.Application:
    """يركّب /api/ai على تطبيق قائم، أو يبني تطبيقًا مستقلًا للاختبارات."""
    app = app if app is not None else web.Application()
    session_limiter = RateLimiter(*SESSION_LIMIT)
    ip_limiter = RateLimiter(*IP_LIMIT)

    async def ai(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        if request.content_length and request.content_length > 4096:
            return _json({"ok": False, "error": "invalid"}, 413, origin)
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return _json({"ok": False, "error": "invalid"}, 400, origin)
        if not isinstance(payload, dict):
            return _json({"ok": False, "error": "invalid"}, 400, origin)
        question = clean_question(payload.get("question"))
        if not question:
            return _json({"ok": False, "error": "invalid"}, 400, origin)

        peer = peer_of(request)
        session_id = clean_session(payload.get("session_id"), fallback=peer)
        if not session_limiter.allow(session_id) or not ip_limiter.allow(peer):
            return _json({"ok": False, "error": "busy"}, 429, origin)

        settings = get_settings()
        key = settings.gemini_api_key or settings.google_api_key
        if not key:
            logger.warning("ai endpoint called without a gemini key configured")
            return _json({"ok": False, "error": "unavailable"}, 503, origin)

        try:
            answer = await ask_gemini(question, key=key, model=settings.gemini_model)
        except httpx.TimeoutException:
            logger.warning("ai upstream timed out")
            return _json({"ok": False, "error": "timeout"}, 504, origin)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            logger.warning("ai upstream status %s", status)
            if status == 429:
                return _json({"ok": False, "error": "busy"}, 429, origin)
            return _json({"ok": False, "error": "unavailable"}, 502, origin)
        except Exception:  # noqa: BLE001
            logger.exception("ai upstream failed")
            return _json({"ok": False, "error": "unavailable"}, 502, origin)

        if not answer:
            return _json({"ok": True, "answer": REFUSAL}, 200, origin)
        return _json({"ok": True, "answer": answer}, 200, origin)

    async def ai_options(_request: web.Request) -> web.Response:
        return _json({}, 204, _request.headers.get("Origin"))

    app.router.add_route("OPTIONS", AI_PATH, ai_options)
    app.router.add_post(AI_PATH, ai)
    return app


def add_ai_routes(app: web.Application) -> None:
    """يركّب /api/ai على تطبيق الويب القائم (نفس المنطق والحدود)."""
    build_ai_app(app)
