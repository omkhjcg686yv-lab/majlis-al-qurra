"""إشعارات Web Push: اشتراك المتصفح، وحفظه، وإرسال من السيرفر بمفاتيح VAPID.

المفاتيح: لو فيه `VAPID_PRIVATE_KEY`/`VAPID_PUBLIC_KEY` في البيئة تُستخدم أولًا؛
وإلا تُقرأ من ملف داخل مجلد البيانات؛ وإن لم يوجد الملف يُولَّد زوج مفاتيح مرة
واحدة ويُحفظ هناك بصلاحيات ٦٠٠. لا حاجة أن يضع أحد أي متغيّر بإيده. المفتاح
الخاص لا يُرجع ولا يُسجَّل أبدًا؛ المسار العام يرجّع المفتاح العام وحده لأنه
مصمم أصلًا ليكون عامًا. الاشتراكات تُحفظ في ملف داخل مجلد البيانات فتبقى بعد
أي deploy. ولا نلمس أي مسار قائم: هذا الملف يضيف مسارات تحت /api/push فقط.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
from pathlib import Path

from aiohttp import web

from bot.web.ai_assistant import PLATFORM_ORIGIN, _cors_headers
from bot.web.exam_results import RateLimiter
from bot.web.store import data_dir

logger = logging.getLogger(__name__)

PUSH_PREFIX = "/api/push"
SUBSCRIBE_PATH = f"{PUSH_PREFIX}/subscribe"
UNSUBSCRIBE_PATH = f"{PUSH_PREFIX}/unsubscribe"
PUBLIC_KEY_PATH = f"{PUSH_PREFIX}/public-key"
TEST_PATH = f"{PUSH_PREFIX}/test"

SUBSCRIBE_LIMIT = (10, 60)      # اشتراكات/دقيقة لكل عنوان
SEND_LIMIT = (5, 60)            # إشعارات/دقيقة لكل عنوان
MAX_ENDPOINT = 500
MAX_KEYS = 200
MAX_SUBSCRIPTIONS = 5000


def store_path() -> Path:
    override = os.environ.get("PUSH_STORE_PATH", "").strip()
    if override:
        return Path(override)
    return data_dir() / "push_subscriptions.json"


VAPID_FILE = "vapid.json"

_KEYS: dict[str, str] | None = None


def vapid_path() -> Path:
    override = os.environ.get("VAPID_KEY_PATH", "").strip()
    if override:
        return Path(override)
    return data_dir() / VAPID_FILE


def _b64u(raw: bytes) -> str:
    """base64url بلا حشو — الشكل الذي يفهمه Web Push."""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def generate_vapid_keys() -> tuple[str, str]:
    """زوج مفاتيح VAPID جديد: (العام، الخاص) بصيغة base64url."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private_key = ec.generate_private_key(ec.SECP256R1())
    private_bytes = private_key.private_numbers().private_value.to_bytes(32, "big")
    public_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return _b64u(public_bytes), _b64u(private_bytes)


def _read_key_file(path: Path) -> dict[str, str] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.exception("vapid key file is unreadable; a new pair will be generated")
        return None
    if not isinstance(data, dict):
        return None
    public = str(data.get("public_key") or "").strip()
    private = str(data.get("private_key") or "").strip()
    if not public or not private:
        return None
    return {"public": public, "private": private, "source": "file"}


def _write_key_file(path: Path, public: str, private: str) -> bool:
    """كتابة ذرّية بصلاحيات ٦٠٠ — المفتاح الخاص لا يخرج من السيرفر."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        payload = {"public_key": public, "private_key": private, "created_at": int(time.time())}
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:  # pragma: no cover - منصة لا تدعم chmod
            pass
        return True
    except OSError:
        logger.exception("could not persist vapid keys")
        return False


def ensure_vapid() -> dict[str, str]:
    """يضمن وجود زوج مفاتيح جاهز: البيئة، ثم الملف، ثم توليد مرة واحدة."""
    global _KEYS
    if _KEYS is not None:
        return _KEYS
    env_public = (os.environ.get("VAPID_PUBLIC_KEY") or "").strip()
    env_private = (os.environ.get("VAPID_PRIVATE_KEY") or "").strip()
    if env_public and env_private:
        _KEYS = {"public": env_public, "private": env_private, "source": "env"}
        return _KEYS
    path = vapid_path()
    stored = _read_key_file(path)
    if stored is not None:
        _KEYS = stored
        logger.info("vapid keys loaded from %s", path)
        return _KEYS
    try:
        public, private = generate_vapid_keys()
    except Exception:  # noqa: BLE001 - لو المكتبة غائبة نكمل بلا إشعارات
        logger.exception("could not generate vapid keys")
        _KEYS = {"public": env_public, "private": env_private, "source": "none"}
        return _KEYS
    if not _write_key_file(path, public, private):
        _KEYS = {"public": public, "private": private, "source": "memory"}
    else:
        logger.info("vapid keys generated and saved to %s", path)
        _KEYS = {"public": public, "private": private, "source": "generated"}
    return _KEYS


def reset_cache() -> None:
    """للاختبارات: تفريغ الذاكرة المؤقتة للمفاتيح."""
    global _KEYS
    _KEYS = None


def vapid_public_key() -> str:
    return ensure_vapid().get("public", "")


def vapid_private_key() -> str:
    return ensure_vapid().get("private", "")


def vapid_subject() -> str:
    return (os.environ.get("VAPID_SUBJECT") or "mailto:owner@example.com").strip()


def push_ready() -> bool:
    keys = ensure_vapid()
    return bool(keys.get("public") and keys.get("private"))


class SubscriptionStore:
    """اشتراكات المتصفح في ملف JSON واحد، بكتابة ذرّية عند كل تغيير."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or store_path()
        self._lock = asyncio.Lock()
        self._items: list[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError:
            logger.exception("could not read push subscriptions")
            return
        try:
            data = json.loads(raw)
        except ValueError:
            logger.warning("push subscriptions file is not valid JSON")
            return
        if isinstance(data, list):
            self._items = [row for row in data if isinstance(row, dict) and row.get("endpoint")]

    def _flush(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._items, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            logger.exception("could not persist push subscriptions")

    @staticmethod
    def _clean(payload) -> dict | None:
        """اشتراك المتصفح كما يرسله PushManager: endpoint + keys.p256dh/auth."""
        if not isinstance(payload, dict):
            return None
        sub = payload.get("subscription") if "subscription" in payload else payload
        if not isinstance(sub, dict):
            return None
        endpoint = sub.get("endpoint")
        keys = sub.get("keys") or {}
        if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
            return None
        if len(endpoint) > MAX_ENDPOINT or not isinstance(keys, dict):
            return None
        p256dh = keys.get("p256dh")
        auth = keys.get("auth")
        if not isinstance(p256dh, str) or not isinstance(auth, str):
            return None
        if not (10 <= len(p256dh) <= MAX_KEYS) or not (4 <= len(auth) <= MAX_KEYS):
            return None
        user_id = payload.get("user_id")
        try:
            user_id = int(user_id) if user_id is not None else None
        except (TypeError, ValueError):
            user_id = None
        return {
            "endpoint": endpoint,
            "keys": {"p256dh": p256dh, "auth": auth},
            "user_id": user_id,
            "created_at": int(time.time()),
        }

    async def add(self, payload) -> dict | None:
        row = self._clean(payload)
        if row is None:
            return None
        async with self._lock:
            for existing in self._items:
                if existing.get("endpoint") == row["endpoint"]:
                    existing["keys"] = row["keys"]
                    existing["user_id"] = row["user_id"] or existing.get("user_id")
                    self._flush()
                    return existing
            if len(self._items) >= MAX_SUBSCRIPTIONS:
                self._items = self._items[-MAX_SUBSCRIPTIONS:]
            self._items.append(row)
            self._flush()
            return row

    async def remove(self, endpoint: str) -> bool:
        async with self._lock:
            before = len(self._items)
            self._items = [row for row in self._items if row.get("endpoint") != endpoint]
            changed = len(self._items) != before
            if changed:
                self._flush()
            return changed

    async def drop(self, endpoint: str) -> None:
        await self.remove(endpoint)

    def oldest(self) -> dict | None:
        return self._items[0] if self._items else None

    def all(self) -> list[dict]:
        return list(self._items)

    def __len__(self) -> int:
        return len(self._items)


async def send_one(subscription: dict, payload: dict) -> tuple[bool, str]:
    """يرسل إشعارًا واحدًا. يعيد (نجح، سبب الفشل)."""
    if not push_ready():
        return False, "not_configured"
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:  # pragma: no cover - يعتمد على وجود المكتبة في الصورة
        logger.error("pywebpush is not installed")
        return False, "library_missing"
    data = json.dumps(payload, ensure_ascii=False)
    info = {
        "endpoint": subscription["endpoint"],
        "keys": subscription.get("keys") or {},
    }
    try:
        await asyncio.to_thread(
            webpush,
            subscription_info=info,
            data=data,
            vapid_private_key=vapid_private_key(),
            vapid_claims={"sub": vapid_subject()},
            timeout=15,
        )
        return True, ""
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        logger.warning("web push failed: %s (status=%s)", exc, status)
        return False, f"push_failed:{status or 'unknown'}"
    except Exception:  # noqa: BLE001
        logger.exception("web push failed unexpectedly")
        return False, "push_failed"


async def send_to_all(store: SubscriptionStore, payload: dict) -> dict:
    sent = failed = 0
    gone: list[str] = []
    for sub in store.all():
        ok, reason = await send_one(sub, payload)
        if ok:
            sent += 1
        else:
            failed += 1
            if reason.endswith(":404") or reason.endswith(":410"):
                gone.append(sub["endpoint"])
    for endpoint in gone:
        await store.drop(endpoint)
    return {"sent": sent, "failed": failed, "removed": len(gone)}


def build_push_app(app: web.Application | None = None, store: SubscriptionStore | None = None,
                   admin_token: str | None = None) -> web.Application:
    app = app if app is not None else web.Application()
    subscriptions = store if store is not None else SubscriptionStore()
    subscribe_limiter = RateLimiter(*SUBSCRIBE_LIMIT)
    send_limiter = RateLimiter(*SEND_LIMIT)

    def _origin(request: web.Request) -> str | None:
        return request.headers.get("Origin")

    def _peer(request: web.Request) -> str:
        return (
            request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            or request.remote
            or "unknown"
        )

    async def subscribe(request: web.Request) -> web.Response:
        origin = _origin(request)
        if not subscribe_limiter.allow(_peer(request)):
            return web.json_response({"ok": False, "error": "busy"}, status=429, headers=_cors_headers(origin))
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "invalid"}, status=400, headers=_cors_headers(origin))
        row = await subscriptions.add(payload)
        if row is None:
            return web.json_response(
                {"ok": False, "error": "invalid_subscription"}, status=400, headers=_cors_headers(origin)
            )
        logger.info("push subscription stored (%s total)", len(subscriptions))
        return web.json_response(
            {"ok": True, "count": len(subscriptions), "ready": push_ready()},
            headers=_cors_headers(origin),
        )

    async def unsubscribe(request: web.Request) -> web.Response:
        origin = _origin(request)
        if not subscribe_limiter.allow(_peer(request)):
            return web.json_response({"ok": False, "error": "busy"}, status=429, headers=_cors_headers(origin))
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "invalid"}, status=400, headers=_cors_headers(origin))
        endpoint = ""
        if isinstance(payload, dict):
            endpoint = payload.get("endpoint") or (payload.get("subscription") or {}).get("endpoint") or ""
        if not isinstance(endpoint, str) or not endpoint:
            return web.json_response({"ok": False, "error": "invalid"}, status=400, headers=_cors_headers(origin))
        removed = await subscriptions.remove(endpoint)
        return web.json_response(
            {"ok": True, "removed": removed, "count": len(subscriptions)}, headers=_cors_headers(origin)
        )

    async def public_key(request: web.Request) -> web.Response:
        origin = _origin(request)
        return web.json_response(
            {
                "ok": True,
                "publicKey": vapid_public_key(),
                "enabled": push_ready(),
                "count": len(subscriptions),
            },
            headers=_cors_headers(origin),
        )

    async def send_test(request: web.Request) -> web.Response:
        """إشعار تجريبي لأقدم اشتراك — يحتاج سرّ القراءة نفسه."""
        origin = _origin(request)
        token = (request.headers.get("Authorization") or "").replace("Bearer ", "").strip()
        if not admin_token or token != admin_token:
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401, headers=_cors_headers(origin))
        if not send_limiter.allow(_peer(request)):
            return web.json_response({"ok": False, "error": "busy"}, status=429, headers=_cors_headers(origin))
        if not push_ready():
            return web.json_response(
                {"ok": False, "error": "not_configured"}, status=503, headers=_cors_headers(origin)
            )
        target = subscriptions.oldest()
        if target is None:
            return web.json_response(
                {"ok": False, "error": "no_subscriptions"}, status=404, headers=_cors_headers(origin)
            )
        payload = {
            "title": "مجلس القراء",
            "body": "الإشعارات شغالة — ده إشعار تجريبي.",
            "url": "./",
        }
        ok, reason = await send_one(target, payload)
        if not ok:
            return web.json_response(
                {"ok": False, "error": reason}, status=502, headers=_cors_headers(origin)
            )
        return web.json_response({"ok": True, "sent": 1}, headers=_cors_headers(origin))

    async def options(request: web.Request) -> web.Response:
        return web.json_response({}, status=204, headers=_cors_headers(_origin(request)))

    async def ready(_app: web.Application) -> None:
        """توليد المفاتيح أول ما يقوم السيرفر، وأيضًا أول استخدام لو فشل التوليد."""
        try:
            keys = await asyncio.to_thread(ensure_vapid)
            logger.info("web push keys ready (source=%s)", keys.get("source"))
        except Exception:  # noqa: BLE001 - لا نُسقط السيرفر بسبب الإشعارات
            logger.exception("web push key setup failed")

    app.on_startup.append(ready)

    for path in (SUBSCRIBE_PATH, UNSUBSCRIBE_PATH, PUBLIC_KEY_PATH, TEST_PATH):
        app.router.add_route("OPTIONS", path, options)
    app.router.add_post(SUBSCRIBE_PATH, subscribe)
    app.router.add_post(UNSUBSCRIBE_PATH, unsubscribe)
    app.router.add_get(PUBLIC_KEY_PATH, public_key)
    app.router.add_post(TEST_PATH, send_test)
    return app


def add_push_routes(app: web.Application, admin_token: str | None = None) -> None:
    build_push_app(app, admin_token=admin_token)
    try:
        ensure_vapid()
    except Exception:  # noqa: BLE001 - الإشعارات لا تُسقط الإقلاع
        logger.exception("web push key setup failed at import")
