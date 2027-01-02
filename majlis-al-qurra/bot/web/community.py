"""المجالس: مجتمع المنصة — حساب باسم وصورة، مجالس، منشورات، تعليقات، إعجاب، وبلاغات.

الصفحة على GitHub Pages ثابتة، فالحساب جهازي: المستخدم يكتب اسمه ويختار صورة،
فيرجّع السيرفر توكنًا يُحفظ على الجهاز ويُرسل في الترويسة. لا إيميل ولا باسورد
ولا استرجاع كلمة سر، ولا شيء شخصي غير الاسم والصورة التي اختارها بنفسه.

التخزين في قاعدة SQLite مستقلة بجانب قاعدة البوت داخل /data، فلا تلمس جداول
البوت القائمة. القراءة عامة، والكتابة تحتاج توكنًا وحدًّا للطلبات، والمنشور
الذي يبلغ عنه أكثر من واحد يُخفى تلقائيًا حتى يراجعه المالك بسرّ القراءة نفسه.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiohttp import web

from bot.web.exam_results import RateLimiter

logger = logging.getLogger(__name__)

COMMUNITY_PREFIX = "/api/community"
PLATFORM_ORIGIN = "https://omkhjcg686yv-lab.github.io"

BOARDS: tuple[dict, ...] = (
    {"id": "quran", "title": "القرآن", "note": "تلاوات وأحكام وورد وحفظ"},
    {"id": "hadith", "title": "الحديث", "note": "أحاديث وشروح وأسانيد"},
    {"id": "tafsir", "title": "التفسير", "note": "معاني الآيات وكلام المفسرين"},
    {"id": "ilm", "title": "العلم", "note": "فوائد وكتب ومكتبة"},
    {"id": "arabic", "title": "اللغة العربية", "note": "نحو وصرف وإعراب"},
    {"id": "questions", "title": "أسئلة", "note": "اسأل وأجاوبك الناس"},
    {"id": "competitions", "title": "مسابقات", "note": "تحديات وإعلانات المسابقات"},
)
BOARD_IDS = tuple(b["id"] for b in BOARDS)

# غرف المحادثة الحيّة: الرسايل بتتسحب بالـpolling كل شوية، مش WebSocket
ROOMS: tuple[dict, ...] = (
    {"id": "general", "title": "الغرفة العامة", "note": "اتكلم مع اللي فاتح المنصة دلوقتي"},
)
ROOM_IDS = tuple(r["id"] for r in ROOMS)

NAME_MIN = 2
NAME_MAX = 24
POST_MAX = 600
COMMENT_MAX = 300
REASON_MAX = 200
PAGE_DEFAULT = 20
PAGE_MAX = 50
MESSAGE_MAX = 400
CHAT_PAGE_DEFAULT = 50
CHAT_PAGE_MAX = 100

MAX_BODY = 256 * 1024
AVATAR_MAX_BYTES = 40 * 1024
IMAGE_MAX_BYTES = 160 * 1024

HIDE_AFTER_REPORTS = 2

# كود استرجاع الحساب: ١٠ حروف من أبجدية من غير الحروف اللي بتتلخبط في الكتابة
RECOVERY_LEN = 10
RECOVERY_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
RECOVER_LIMIT = (5, 3600)          # محاولات استرجاع لكل عنوان في الساعة
RECOVERY_ISSUE_LIMIT = (3, 3600)   # تبديل كود لكل مستخدم في الساعة

# (عدد الطلبات، النافذة بالثواني)
POST_LIMIT = (3, 60)
COMMENT_LIMIT = (8, 60)
LIKE_LIMIT = (40, 60)
REPORT_LIMIT = (5, 3600)
MESSAGE_LIMIT = (1, 3)      # رسالة واحدة كل ٣ ثواني على الأقل
REGISTER_LIMIT = (6, 600)
IP_LIMIT = (150, 60)
# قراءة الغرفة بتتكرر كل ثواني من نفس العنوان (وأحيانًا عشرات المستخدمين على
# نفس عنوان الشبكة)، فلها سقف أوسع من باقي الطلبات اللي بيكتب فيها.
CHAT_READ_LIMIT = (900, 60)

DATA_URL_RE = re.compile(r"^data:image/(jpeg|jpg|png|webp);base64,([A-Za-z0-9+/=\s]+)$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash  TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    avatar      BLOB,
    avatar_type TEXT,
    avatar_v    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    recovery_hash TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS posts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    board      TEXT NOT NULL,
    user_id    INTEGER NOT NULL,
    text       TEXT NOT NULL,
    image      BLOB,
    image_type TEXT,
    created_at TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'visible',
    reports    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS posts_board ON posts (board, id DESC);
CREATE TABLE IF NOT EXISTS comments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'visible'
);
CREATE INDEX IF NOT EXISTS comments_post ON comments (post_id, id);
CREATE TABLE IF NOT EXISTS likes (
    post_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (post_id, user_id)
);
CREATE TABLE IF NOT EXISTS reports (
    post_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    reason     TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (post_id, user_id)
);
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    room       TEXT NOT NULL,
    user_id    INTEGER NOT NULL,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'visible',
    reports    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_room ON messages (room, id);
CREATE TABLE IF NOT EXISTS message_reports (
    message_id INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    reason     TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (message_id, user_id)
);
"""


# ── أدوات صغيرة ────────────────────────────────────────────────────────────

def _cors_headers(origin: str | None) -> dict[str, str]:
    """CORS لنطاق المنصة وحده؛ أي أصل آخر لا يحصل على شيء."""
    if origin != PLATFORM_ORIGIN:
        return {}
    return {
        "Access-Control-Allow-Origin": PLATFORM_ORIGIN,
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization",
        "Access-Control-Max-Age": "86400",
        "Vary": "Origin",
    }


def _json(payload: dict, status: int = 200, origin: str | None = None) -> web.Response:
    return web.json_response(payload, status=status, headers=_cors_headers(origin))


def _tz(tz_name: str = "Africa/Cairo") -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Africa/Cairo")


def _stamp(tz_name: str = "Africa/Cairo") -> str:
    return datetime.now(_tz(tz_name)).isoformat(timespec="seconds")


def _text(value, limit: int) -> str:
    """نص نظيف بسطر واحد: نطوي المسافات ونقصّ الطول."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _multi_text(value, limit: int) -> str:
    """نص منشور: يحفظ أسطر المستخدم، ويقصّ الطول، ويمنع الأسطر الفارغة المتكررة."""
    if not isinstance(value, str):
        return ""
    lines = [" ".join(line.split()) for line in value.replace("\r\n", "\n").split("\n")]
    text = "\n".join([line for line in lines if line]).strip()
    return text[:limit]


def parse_image(value, max_bytes: int) -> tuple[bytes, str] | None:
    """صورة base64 من data URL صغيرة، أو None. نتحقق من البايتات لا من الاسم فقط."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > max_bytes * 2:
        return None
    match = DATA_URL_RE.match(value)
    if not match:
        return None
    kind = "jpeg" if match.group(1).lower() == "jpg" else match.group(1).lower()
    try:
        raw = base64.b64decode(match.group(2), validate=True)
    except Exception:  # noqa: BLE001 - أي base64 مشوّه يعني صورة مرفوضة
        return None
    if not raw or len(raw) > max_bytes:
        return None
    if kind == "jpeg" and not raw.startswith(b"\xff\xd8\xff"):
        return None
    if kind == "png" and not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    if kind == "webp" and not (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"):
        return None
    return raw, f"image/{kind}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_recovery_code() -> str:
    """كود استرجاع عشوائي آمن (١٠ حروف) من أبجدية من غير الحروف المتلخبطة."""
    return "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_LEN))


def normalize_recovery_code(value) -> str:
    """ينضّف مدخل المستخدم: حروف كبيرة، شيل الشُرَط والمسافات، وتوحيد المتشابه (O→0، I/L→1)."""
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"[^0-9A-Za-z]", "", value).upper()
    for wrong, right in (("O", "0"), ("I", "1"), ("L", "1")):
        cleaned = cleaned.replace(wrong, right)
    return cleaned[: RECOVERY_LEN + 8]


def format_recovery_code(code: str) -> str:
    """شكل مقروء للعرض: ``XXXX-XXXX-XX``."""
    return f"{code[:4]}-{code[4:8]}-{code[8:]}"


def default_db_path() -> str:
    """ملف المجتمع: بجانب قاعدة البوت إن كانت SQLite، وإلا في /data."""
    override = os.environ.get("COMMUNITY_DB_PATH", "").strip()
    if override:
        return override
    try:
        from bot.config.settings import get_settings

        url = get_settings().database_url or ""
    except Exception:  # noqa: BLE001 - مسار افتراضي أفضل من تعطّل المسار كله
        url = ""
    if url.startswith("sqlite"):
        path = url.split("///", 1)[-1]
        if path and path != ":memory:":
            parent = os.path.dirname(os.path.abspath(path)) or "."
            return os.path.join(parent, "community.db")
    for candidate in ("/data", "./data", "."):
        if os.path.isdir(candidate) and os.access(candidate, os.W_OK):
            return os.path.join(candidate, "community.db")
    return "community.db"


# ── التخزين ────────────────────────────────────────────────────────────────

class CommunityStore:
    """SQLite صغيرة: اتصال لكل طلب داخل خيط، وقفل واحد يمنع تسابق الكتابة."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or default_db_path()
        self._lock = asyncio.Lock()
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _schema(self, conn: sqlite3.Connection) -> None:
        if not self._ready:
            conn.executescript(SCHEMA)
            self._migrate(conn)
            self._ready = True

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """أعمدة اتضافت بعد أول نشر.

        ``CREATE TABLE IF NOT EXISTS`` مش بيضيف عمود على جدول موجود، فالقاعدة
        الحقيقية على /data لازم تتظبط بـ``ALTER TABLE`` — مرة واحدة، وبفحص
        ``PRAGMA table_info`` الأول عشان تتكرر بأمان.
        """
        columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
        if "recovery_hash" not in columns:
            conn.execute("ALTER TABLE users ADD COLUMN recovery_hash TEXT NOT NULL DEFAULT ''")
            logger.info("community users: added recovery_hash column")
        # الفهرس بعد العمود دايمًا: على قاعدة قديمة العمود مش موجود وقت SCHEMA،
        # فتعريف الفهرس جوه SCHEMA كان بيوقّع الترقية كلها (اتمسك باختبار).
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS users_recovery ON users (recovery_hash)"
            " WHERE recovery_hash <> ''"
        )

    async def run(self, work):
        """ينفّذ work(conn) في خيط منفصل ويعيد نتيجته."""
        async with self._lock:
            def call():
                conn = self._connect()
                try:
                    self._schema(conn)
                    with conn:
                        return work(conn)
                finally:
                    conn.close()

            return await asyncio.to_thread(call)


# ── استعلامات ──────────────────────────────────────────────────────────────

def _avatar_url(user_id: int, version: int) -> str:
    return f"{COMMUNITY_PREFIX}/users/{user_id}/avatar?v={version}"


def _author(row: sqlite3.Row) -> dict:
    """صاحب المنشور أو التعليق من صف فيه user_id أو id، مع رابط صورته إن وجدت."""
    keys = row.keys()
    user_id = row["user_id"] if "user_id" in keys else row["id"]
    has_avatar = bool(row["has_avatar"]) if "has_avatar" in keys else bool(row["avatar"])
    version = row["avatar_v"] if "avatar_v" in keys else 0
    return {
        "id": user_id,
        "name": row["name"],
        "avatar": _avatar_url(user_id, version) if has_avatar else "",
    }


POST_COLUMNS = """
    p.id, p.board, p.text, p.created_at, p.status, p.user_id, p.reports,
    (p.image IS NOT NULL) AS has_image,
    u.name, u.avatar_v, (u.avatar IS NOT NULL) AS has_avatar,
    (SELECT COUNT(*) FROM likes l WHERE l.post_id = p.id) AS likes,
    (SELECT COUNT(*) FROM comments c WHERE c.post_id = p.id AND c.status = 'visible') AS comments
"""


def _post_dict(row: sqlite3.Row, viewer_id: int, liked: bool = False) -> dict:
    author = _author(row)
    return {
        "id": row["id"],
        "board": row["board"],
        "text": row["text"],
        "created_at": row["created_at"],
        "author": author,
        "image": f"{COMMUNITY_PREFIX}/posts/{row['id']}/image" if row["has_image"] else "",
        "likes": row["likes"],
        "comments": row["comments"],
        "liked": liked,
        "mine": row["user_id"] == viewer_id,
        "hidden": row["status"] != "visible",
    }


MESSAGE_COLUMNS = """
    m.id, m.room, m.text, m.created_at, m.status, m.user_id, m.reports,
    u.name, u.avatar_v, (u.avatar IS NOT NULL) AS has_avatar
"""


def _message_dict(row: sqlite3.Row, viewer_id: int) -> dict:
    return {
        "id": row["id"],
        "room": row["room"],
        "text": row["text"],
        "created_at": row["created_at"],
        "author": _author(row),
        "mine": row["user_id"] == viewer_id,
        "hidden": row["status"] != "visible",
    }


def _lookup_user(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, name, avatar_v, (avatar IS NOT NULL) AS has_avatar FROM users WHERE token_hash = ?",
        (hash_token(token),),
    ).fetchone()


def _viewer(request: web.Request) -> str:
    """التوكن الخام من الترويسة (فارغ إن لم يوجد)."""
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("bearer "):
        return ""
    token = header[7:].strip()
    if not token or len(token) > 128:
        return ""
    return token


def _peer(request: web.Request) -> str:
    return (
        request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or request.remote
        or "unknown"
    )


# ── التطبيق ────────────────────────────────────────────────────────────────

def build_community_app(
    app: web.Application | None = None,
    store: CommunityStore | None = None,
    admin_token: str = "",
) -> web.Application:
    app = app if app is not None else web.Application(client_max_size=MAX_BODY)
    db = store if store is not None else CommunityStore()

    register_limiter = RateLimiter(*REGISTER_LIMIT)
    ip_limiter = RateLimiter(*IP_LIMIT)
    chat_read_limiter = RateLimiter(*CHAT_READ_LIMIT)
    post_limiter = RateLimiter(*POST_LIMIT)
    comment_limiter = RateLimiter(*COMMENT_LIMIT)
    like_limiter = RateLimiter(*LIKE_LIMIT)
    report_limiter = RateLimiter(*REPORT_LIMIT)
    message_limiter = RateLimiter(*MESSAGE_LIMIT)
    recover_limiter = RateLimiter(*RECOVER_LIMIT)
    recovery_issue_limiter = RateLimiter(*RECOVERY_ISSUE_LIMIT)

    async def _body(request: web.Request, origin: str | None):
        """جسم JSON أو (None، رد جاهز)."""
        if request.content_length and request.content_length > MAX_BODY:
            return None, _json({"ok": False, "error": "too_large"}, 413, origin)
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return None, _json({"ok": False, "error": "invalid"}, 400, origin)
        if not isinstance(payload, dict):
            return None, _json({"ok": False, "error": "invalid"}, 400, origin)
        return payload, None

    async def _me(request: web.Request):
        """(صف المستخدم أو None، التوكن)."""
        token = _viewer(request)
        if not token:
            return None, ""
        row = await db.run(lambda conn: _lookup_user(conn, token))
        return row, token

    def _guard(request: web.Request, origin: str | None):
        if not ip_limiter.allow(_peer(request)):
            return _json({"ok": False, "error": "busy"}, 429, origin)
        return None

    # ── الحساب ─────────────────────────────────────────────────────────

    async def register(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        name = _text(payload.get("name"), NAME_MAX)
        if len(name) < NAME_MIN:
            return _json({"ok": False, "error": "invalid_name"}, 400, origin)
        avatar = None
        if payload.get("avatar"):
            avatar = parse_image(payload.get("avatar"), AVATAR_MAX_BYTES)
            if avatar is None:
                return _json({"ok": False, "error": "invalid_avatar"}, 400, origin)
        if not register_limiter.allow(_peer(request)):
            return _json({"ok": False, "error": "busy"}, 429, origin)

        token = secrets.token_urlsafe(32)
        recovery_code = new_recovery_code()
        stamp = _stamp()
        blob, kind = (avatar if avatar else (None, None))

        def work(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO users (token_hash, name, avatar, avatar_type, avatar_v, created_at,"
                " last_seen, recovery_hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    hash_token(token),
                    name,
                    blob,
                    kind,
                    1 if blob else 0,
                    stamp,
                    stamp,
                    hash_token(recovery_code),
                ),
            )
            return int(cur.lastrowid)

        user_id = await db.run(work)
        logger.info("community user created id=%s", user_id)
        return _json(
            {
                "ok": True,
                "token": token,
                "recovery_code": format_recovery_code(recovery_code),
                "user": {
                    "id": user_id,
                    "name": name,
                    "avatar": _avatar_url(user_id, 1) if blob else "",
                },
            },
            201,
            origin,
        )

    async def get_me(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        row, _token = await _me(request)
        if row is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        return _json({"ok": True, "user": _author(row)}, 200, origin)

    async def update_me(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        row, _token = await _me(request)
        if row is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        name = _text(payload.get("name"), NAME_MAX) if payload.get("name") else row["name"]
        if len(name) < NAME_MIN:
            return _json({"ok": False, "error": "invalid_name"}, 400, origin)
        avatar = None
        if payload.get("avatar"):
            avatar = parse_image(payload.get("avatar"), AVATAR_MAX_BYTES)
            if avatar is None:
                return _json({"ok": False, "error": "invalid_avatar"}, 400, origin)

        def work(conn: sqlite3.Connection) -> int:
            if avatar:
                blob, kind = avatar
                conn.execute(
                    "UPDATE users SET name = ?, avatar = ?, avatar_type = ?, avatar_v = avatar_v + 1,"
                    " last_seen = ? WHERE id = ?",
                    (name, blob, kind, _stamp(), row["id"]),
                )
            else:
                conn.execute(
                    "UPDATE users SET name = ?, last_seen = ? WHERE id = ?",
                    (name, _stamp(), row["id"]),
                )
            fresh = conn.execute(
                "SELECT id, name, avatar_v, (avatar IS NOT NULL) AS has_avatar FROM users WHERE id = ?",
                (row["id"],),
            ).fetchone()
            return fresh["avatar_v"]

        version = await db.run(work)
        return _json(
            {
                "ok": True,
                "user": {
                    "id": row["id"],
                    "name": name,
                    "avatar": _avatar_url(row["id"], version) if (avatar or row["has_avatar"]) else "",
                },
            },
            200,
            origin,
        )

    async def issue_recovery_code(request: web.Request) -> web.Response:
        """زرار «اعمل كود استرجاع»: كود جديد يبدّل القديم، ويتعرض مرة واحدة بس."""
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        row, _token = await _me(request)
        if row is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        if not recovery_issue_limiter.allow(f"u{row['id']}"):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)
        code = new_recovery_code()
        await db.run(
            lambda conn: conn.execute(
                "UPDATE users SET recovery_hash = ? WHERE id = ?",
                (hash_token(code), row["id"]),
            )
        )
        logger.info("community recovery code issued user=%s", row["id"])
        return _json({"ok": True, "recovery_code": format_recovery_code(code)}, 200, origin)

    async def recover(request: web.Request) -> web.Response:
        """استرجاع حساب بكود: توكن جديد، القديم يبطل، والكود يتجدّد ويتعرض مرة واحدة."""
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        if not recover_limiter.allow(_peer(request)):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        code = normalize_recovery_code(payload.get("code"))
        if len(code) != RECOVERY_LEN:
            return _json({"ok": False, "error": "invalid_code"}, 400, origin)
        digest = hash_token(code)
        token = secrets.token_urlsafe(32)
        fresh_code = new_recovery_code()

        def work(conn: sqlite3.Connection):
            row = conn.execute(
                "SELECT id, name, avatar_v, (avatar IS NOT NULL) AS has_avatar"
                " FROM users WHERE recovery_hash = ?",
                (digest,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE users SET token_hash = ?, recovery_hash = ?, last_seen = ? WHERE id = ?",
                (hash_token(token), hash_token(fresh_code), _stamp(), row["id"]),
            )
            return row

        row = await db.run(work)
        if row is None:
            logger.info("community recover failed peer=%s", _peer(request))
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        logger.info("community recover ok user=%s", row["id"])
        return _json(
            {
                "ok": True,
                "token": token,
                "recovery_code": format_recovery_code(fresh_code),
                "user": {
                    "id": row["id"],
                    "name": row["name"],
                    "avatar": _avatar_url(row["id"], row["avatar_v"]) if row["has_avatar"] else "",
                },
            },
            200,
            origin,
        )

    async def avatar(request: web.Request) -> web.Response:
        try:
            user_id = int(request.match_info.get("user_id", "0"))
        except (TypeError, ValueError):
            user_id = 0
        row = await db.run(
            lambda conn: conn.execute(
                "SELECT avatar, avatar_type FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        )
        if row is None or not row["avatar"]:
            return web.Response(status=404)
        return web.Response(
            body=bytes(row["avatar"]),
            content_type=row["avatar_type"] or "image/jpeg",
            headers={"Cache-Control": "public, max-age=604800"},
        )

    # ── المجالس والمنشورات ─────────────────────────────────────────────

    async def list_boards(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        rows = await db.run(
            lambda conn: conn.execute(
                "SELECT board, COUNT(*) AS total FROM posts WHERE status = 'visible' GROUP BY board"
            ).fetchall()
        )
        counts = {row["board"]: row["total"] for row in rows}
        boards = [
            {
                "id": board["id"],
                "title": board["title"],
                "note": board["note"],
                "posts": int(counts.get(board["id"], 0)),
            }
            for board in BOARDS
        ]
        return _json({"ok": True, "boards": boards}, 200, origin)

    async def list_posts(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        board = request.match_info.get("board", "")
        if board not in BOARD_IDS:
            return _json({"ok": False, "error": "unknown_board"}, 404, origin)
        try:
            before = int(request.query.get("before", "0"))
        except (TypeError, ValueError):
            before = 0
        try:
            limit = int(request.query.get("limit", PAGE_DEFAULT))
        except (TypeError, ValueError):
            limit = PAGE_DEFAULT
        limit = max(1, min(limit, PAGE_MAX))
        row, _token = await _me(request)
        viewer_id = int(row["id"]) if row is not None else 0
        ceiling = before if before > 0 else 2**62

        def work(conn: sqlite3.Connection):
            rows = conn.execute(
                f"SELECT {POST_COLUMNS} FROM posts p JOIN users u ON u.id = p.user_id"
                " WHERE p.board = ? AND p.id < ? AND (p.status = 'visible' OR p.user_id = ?)"
                " ORDER BY p.id DESC LIMIT ?",
                (board, ceiling, viewer_id, limit),
            ).fetchall()
            liked: set[int] = set()
            if viewer_id and rows:
                ids = [r["id"] for r in rows]
                marks = ",".join("?" for _ in ids)
                liked = {
                    r["post_id"]
                    for r in conn.execute(
                        f"SELECT post_id FROM likes WHERE user_id = ? AND post_id IN ({marks})",
                        (viewer_id, *ids),
                    ).fetchall()
                }
            return rows, liked

        rows, liked = await db.run(work)
        posts = [_post_dict(row, viewer_id, row["id"] in liked) for row in rows]
        next_before = rows[-1]["id"] if len(rows) >= limit else 0
        return _json(
            {
                "ok": True,
                "board": board,
                "posts": posts,
                "has_more": bool(next_before),
                "next_before": next_before,
            },
            200,
            origin,
        )

    async def create_post(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        board = request.match_info.get("board", "")
        if board not in BOARD_IDS:
            return _json({"ok": False, "error": "unknown_board"}, 404, origin)
        row, _token = await _me(request)
        if row is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        text = _multi_text(payload.get("text"), POST_MAX)
        image = None
        if payload.get("image"):
            image = parse_image(payload.get("image"), IMAGE_MAX_BYTES)
            if image is None:
                return _json({"ok": False, "error": "invalid_image"}, 400, origin)
        if not text and image is None:
            return _json({"ok": False, "error": "empty"}, 400, origin)
        if not post_limiter.allow(f"u{row['id']}"):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)

        stamp = _stamp()
        blob, kind = image if image else (None, None)

        def work(conn: sqlite3.Connection):
            cur = conn.execute(
                "INSERT INTO posts (board, user_id, text, image, image_type, created_at, status)"
                " VALUES (?, ?, ?, ?, ?, ?, 'visible')",
                (board, row["id"], text, blob, kind, stamp),
            )
            return conn.execute(
                f"SELECT {POST_COLUMNS} FROM posts p JOIN users u ON u.id = p.user_id WHERE p.id = ?",
                (int(cur.lastrowid),),
            ).fetchone()

        fresh = await db.run(work)
        return _json({"ok": True, "post": _post_dict(fresh, int(row["id"]))}, 201, origin)

    async def get_post(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        try:
            post_id = int(request.match_info.get("post_id", "0"))
        except (TypeError, ValueError):
            post_id = 0
        row, _token = await _me(request)
        viewer_id = int(row["id"]) if row is not None else 0

        def work(conn: sqlite3.Connection):
            found = conn.execute(
                f"SELECT {POST_COLUMNS} FROM posts p JOIN users u ON u.id = p.user_id WHERE p.id = ?",
                (post_id,),
            ).fetchone()
            if found is None:
                return None, [], False
            if found["status"] != "visible" and found["user_id"] != viewer_id:
                return None, [], False
            comments = conn.execute(
                "SELECT c.id, c.text, c.created_at, c.user_id, u.name, u.avatar_v,"
                " (u.avatar IS NOT NULL) AS has_avatar"
                " FROM comments c JOIN users u ON u.id = c.user_id"
                " WHERE c.post_id = ? AND c.status = 'visible' ORDER BY c.id ASC LIMIT 200",
                (post_id,),
            ).fetchall()
            liked = False
            if viewer_id:
                liked = (
                    conn.execute(
                        "SELECT 1 FROM likes WHERE post_id = ? AND user_id = ?",
                        (post_id, viewer_id),
                    ).fetchone()
                    is not None
                )
            return found, comments, liked

        found, comments, liked = await db.run(work)
        if found is None:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        return _json(
            {
                "ok": True,
                "post": _post_dict(found, viewer_id, liked),
                "comments": [
                    {
                        "id": c["id"],
                        "text": c["text"],
                        "created_at": c["created_at"],
                        "author": _author(c),
                        "mine": c["user_id"] == viewer_id,
                    }
                    for c in comments
                ],
            },
            200,
            origin,
        )

    async def add_comment(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        row, _token = await _me(request)
        if row is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        try:
            post_id = int(request.match_info.get("post_id", "0"))
        except (TypeError, ValueError):
            post_id = 0
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        text = _multi_text(payload.get("text"), COMMENT_MAX)
        if not text:
            return _json({"ok": False, "error": "empty"}, 400, origin)
        if not comment_limiter.allow(f"u{row['id']}"):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)
        stamp = _stamp()

        def work(conn: sqlite3.Connection):
            post = conn.execute(
                "SELECT id, status FROM posts WHERE id = ?", (post_id,)
            ).fetchone()
            if post is None or post["status"] == "removed":
                return None
            cur = conn.execute(
                "INSERT INTO comments (post_id, user_id, text, created_at, status)"
                " VALUES (?, ?, ?, ?, 'visible')",
                (post_id, row["id"], text, stamp),
            )
            return int(cur.lastrowid)

        comment_id = await db.run(work)
        if comment_id is None:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        return _json(
            {
                "ok": True,
                "comment": {
                    "id": comment_id,
                    "text": text,
                    "created_at": stamp,
                    "author": _author(row),
                    "mine": True,
                },
            },
            201,
            origin,
        )

    async def toggle_like(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        row, _token = await _me(request)
        if row is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        try:
            post_id = int(request.match_info.get("post_id", "0"))
        except (TypeError, ValueError):
            post_id = 0
        if not like_limiter.allow(f"u{row['id']}"):
            return _json({"ok": False, "error": "busy"}, 429, origin)

        def work(conn: sqlite3.Connection):
            post = conn.execute(
                "SELECT id FROM posts WHERE id = ? AND status != 'removed'", (post_id,)
            ).fetchone()
            if post is None:
                return None
            existing = conn.execute(
                "SELECT 1 FROM likes WHERE post_id = ? AND user_id = ?", (post_id, row["id"])
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO likes (post_id, user_id, created_at) VALUES (?, ?, ?)",
                    (post_id, row["id"], _stamp()),
                )
                liked = True
            else:
                conn.execute(
                    "DELETE FROM likes WHERE post_id = ? AND user_id = ?", (post_id, row["id"])
                )
                liked = False
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM likes WHERE post_id = ?", (post_id,)
            ).fetchone()["n"]
            return liked, int(total)

        result = await db.run(work)
        if result is None:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        liked, total = result
        return _json({"ok": True, "liked": liked, "likes": total}, 200, origin)

    async def report_post(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        row, _token = await _me(request)
        if row is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        try:
            post_id = int(request.match_info.get("post_id", "0"))
        except (TypeError, ValueError):
            post_id = 0
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        reason = _text(payload.get("reason"), REASON_MAX)
        if not report_limiter.allow(f"u{row['id']}"):
            return _json({"ok": False, "error": "busy"}, 429, origin)

        def work(conn: sqlite3.Connection):
            post = conn.execute(
                "SELECT id, user_id, status FROM posts WHERE id = ?", (post_id,)
            ).fetchone()
            if post is None:
                return None
            if post["user_id"] == row["id"]:
                return "own"
            existing = conn.execute(
                "SELECT 1 FROM reports WHERE post_id = ? AND user_id = ?", (post_id, row["id"])
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO reports (post_id, user_id, reason, created_at) VALUES (?, ?, ?, ?)",
                    (post_id, row["id"], reason, _stamp()),
                )
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM reports WHERE post_id = ?", (post_id,)
            ).fetchone()["n"]
            hidden = post["status"] == "hidden"
            if total >= HIDE_AFTER_REPORTS and post["status"] == "visible":
                conn.execute("UPDATE posts SET status = 'hidden' WHERE id = ?", (post_id,))
                hidden = True
            conn.execute("UPDATE posts SET reports = ? WHERE id = ?", (int(total), post_id))
            return hidden, int(total)

        result = await db.run(work)
        if result is None:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        if result == "own":
            return _json({"ok": False, "error": "own_post"}, 400, origin)
        hidden, total = result
        logger.info("community report post=%s total=%s hidden=%s", post_id, total, hidden)
        return _json({"ok": True, "hidden": hidden, "reports": total}, 200, origin)

    async def post_image(request: web.Request) -> web.Response:
        try:
            post_id = int(request.match_info.get("post_id", "0"))
        except (TypeError, ValueError):
            post_id = 0
        row = await db.run(
            lambda conn: conn.execute(
                "SELECT image, image_type FROM posts WHERE id = ?", (post_id,)
            ).fetchone()
        )
        if row is None or not row["image"]:
            return web.Response(status=404)
        return web.Response(
            body=bytes(row["image"]),
            content_type=row["image_type"] or "image/jpeg",
            headers={"Cache-Control": "public, max-age=604800"},
        )

    # ── مراجعة المالك ─────────────────────────────────────────────────

    def _admin_ok(request: web.Request) -> bool:
        if not admin_token:
            return False
        supplied = _viewer(request)
        return bool(supplied) and secrets.compare_digest(supplied, admin_token)

    async def review_list(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        if not _admin_ok(request):
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        rows = await db.run(
            lambda conn: conn.execute(
                f"SELECT {POST_COLUMNS} FROM posts p JOIN users u ON u.id = p.user_id"
                " WHERE p.status = 'hidden' ORDER BY p.reports DESC, p.id DESC LIMIT 100"
            ).fetchall()
        )
        hidden_msgs = await db.run(
            lambda conn: conn.execute(
                f"SELECT {MESSAGE_COLUMNS} FROM messages m JOIN users u ON u.id = m.user_id"
                " WHERE m.status = 'hidden' ORDER BY m.reports DESC, m.id DESC LIMIT 100"
            ).fetchall()
        )
        return _json(
            {
                "ok": True,
                "posts": [
                    {
                        "kind": "post",
                        "id": row["id"],
                        "board": row["board"],
                        "text": row["text"],
                        "created_at": row["created_at"],
                        "author": _author(row),
                        "reports": row["reports"],
                        "comments": row["comments"],
                        "likes": row["likes"],
                    }
                    for row in rows
                ],
                "messages": [
                    {
                        "kind": "message",
                        "id": row["id"],
                        "room": row["room"],
                        "text": row["text"],
                        "created_at": row["created_at"],
                        "author": _author(row),
                        "reports": row["reports"],
                    }
                    for row in hidden_msgs
                ],
            },
            200,
            origin,
        )

    async def review_action(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        if not _admin_ok(request):
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        kind = str(payload.get("kind") or "post").strip().lower()
        if kind not in {"post", "message"}:
            return _json({"ok": False, "error": "invalid"}, 400, origin)
        if kind == "message":
            raw_id = payload.get("message_id", payload.get("id"))
        else:
            raw_id = payload.get("post_id", payload.get("id"))
        try:
            item_id = int(raw_id)
        except (TypeError, ValueError):
            return _json({"ok": False, "error": "invalid"}, 400, origin)
        action = str(payload.get("action") or "").strip().lower()
        if action not in {"keep", "remove"}:
            return _json({"ok": False, "error": "invalid"}, 400, origin)
        status = "visible" if action == "keep" else "removed"
        table = "messages" if kind == "message" else "posts"

        def work(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                f"UPDATE {table} SET status = ?,"
                " reports = CASE WHEN ? = 'visible' THEN 0 ELSE reports END WHERE id = ?",
                (status, status, item_id),
            )
            return cur.rowcount > 0

        done = await db.run(work)
        if not done:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        logger.info("community review %s=%s action=%s", kind, item_id, action)
        return _json({"ok": True, "kind": kind, "status": status}, 200, origin)

    # ── غرف المحادثة ─────────────────────────────────────────────────

    async def list_rooms(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked

        def work(conn: sqlite3.Connection):
            counts = {
                row["room"]: row["total"]
                for row in conn.execute(
                    "SELECT room, COUNT(*) AS total FROM messages WHERE status = 'visible'"
                    " GROUP BY room"
                ).fetchall()
            }
            lasts = {
                row["room"]: {
                    "text": row["text"][:90],
                    "created_at": row["created_at"],
                    "name": row["name"],
                }
                for row in conn.execute(
                    "SELECT m.room, m.text, m.created_at, u.name FROM messages m"
                    " JOIN users u ON u.id = m.user_id"
                    " WHERE m.status = 'visible' AND m.id = ("
                    "   SELECT MAX(id) FROM messages WHERE room = m.room AND status = 'visible')"
                ).fetchall()
            }
            return counts, lasts

        counts, lasts = await db.run(work)
        rooms = [
            {
                "id": room["id"],
                "title": room["title"],
                "note": room["note"],
                "messages": int(counts.get(room["id"], 0)),
                "last": lasts.get(room["id"]),
            }
            for room in ROOMS
        ]
        return _json({"ok": True, "rooms": rooms}, 200, origin)

    async def list_messages(request: web.Request) -> web.Response:
        """رسايل الغرفة: من غير after بترجّع آخر ٥٠، وبـafter بترجّع اللي بعده بس."""
        origin = request.headers.get("Origin")
        room = request.match_info.get("room", "")
        if room not in ROOM_IDS:
            return _json({"ok": False, "error": "unknown_room"}, 404, origin)
        if not chat_read_limiter.allow(_peer(request)):
            return _json({"ok": False, "error": "busy"}, 429, origin)
        try:
            after = int(request.query.get("after", "0"))
        except (TypeError, ValueError):
            after = 0
        try:
            limit = int(request.query.get("limit", CHAT_PAGE_DEFAULT))
        except (TypeError, ValueError):
            limit = CHAT_PAGE_DEFAULT
        limit = max(1, min(limit, CHAT_PAGE_MAX))
        after = max(0, after)
        row, _token = await _me(request)
        viewer_id = int(row["id"]) if row is not None else 0

        def work(conn: sqlite3.Connection):
            if after > 0:
                return conn.execute(
                    f"SELECT {MESSAGE_COLUMNS} FROM messages m JOIN users u ON u.id = m.user_id"
                    " WHERE m.room = ? AND m.id > ? AND (m.status = 'visible' OR m.user_id = ?)"
                    " ORDER BY m.id ASC LIMIT ?",
                    (room, after, viewer_id, limit),
                ).fetchall()
            rows = conn.execute(
                f"SELECT {MESSAGE_COLUMNS} FROM messages m JOIN users u ON u.id = m.user_id"
                " WHERE m.room = ? AND (m.status = 'visible' OR m.user_id = ?)"
                " ORDER BY m.id DESC LIMIT ?",
                (room, viewer_id, limit),
            ).fetchall()
            return list(reversed(rows))

        rows = await db.run(work)
        messages = [_message_dict(r, viewer_id) for r in rows]
        cursor = rows[-1]["id"] if rows else after
        return _json(
            {"ok": True, "room": room, "messages": messages, "cursor": cursor}, 200, origin
        )

    async def create_message(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        room = request.match_info.get("room", "")
        if room not in ROOM_IDS:
            return _json({"ok": False, "error": "unknown_room"}, 404, origin)
        row, _token = await _me(request)
        if row is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        text = _multi_text(payload.get("text"), MESSAGE_MAX)
        if not text:
            return _json({"ok": False, "error": "empty"}, 400, origin)
        if not message_limiter.allow(f"u{row['id']}"):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)
        stamp = _stamp()

        def work(conn: sqlite3.Connection):
            cur = conn.execute(
                "INSERT INTO messages (room, user_id, text, created_at, status)"
                " VALUES (?, ?, ?, ?, 'visible')",
                (room, row["id"], text, stamp),
            )
            return conn.execute(
                f"SELECT {MESSAGE_COLUMNS} FROM messages m JOIN users u ON u.id = m.user_id"
                " WHERE m.id = ?",
                (int(cur.lastrowid),),
            ).fetchone()

        fresh = await db.run(work)
        return _json(
            {"ok": True, "message": _message_dict(fresh, int(row["id"]))}, 201, origin
        )

    async def report_message(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        row, _token = await _me(request)
        if row is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        try:
            message_id = int(request.match_info.get("message_id", "0"))
        except (TypeError, ValueError):
            message_id = 0
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        reason = _text(payload.get("reason"), REASON_MAX)
        if not report_limiter.allow(f"u{row['id']}"):
            return _json({"ok": False, "error": "busy"}, 429, origin)

        def work(conn: sqlite3.Connection):
            msg = conn.execute(
                "SELECT id, user_id, status FROM messages WHERE id = ?", (message_id,)
            ).fetchone()
            if msg is None:
                return None
            if msg["user_id"] == row["id"]:
                return "own"
            existing = conn.execute(
                "SELECT 1 FROM message_reports WHERE message_id = ? AND user_id = ?",
                (message_id, row["id"]),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO message_reports (message_id, user_id, reason, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (message_id, row["id"], reason, _stamp()),
                )
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM message_reports WHERE message_id = ?", (message_id,)
            ).fetchone()["n"]
            hidden = msg["status"] == "hidden"
            if total >= HIDE_AFTER_REPORTS and msg["status"] == "visible":
                conn.execute("UPDATE messages SET status = 'hidden' WHERE id = ?", (message_id,))
                hidden = True
            conn.execute("UPDATE messages SET reports = ? WHERE id = ?", (int(total), message_id))
            return hidden, int(total)

        result = await db.run(work)
        if result is None:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        if result == "own":
            return _json({"ok": False, "error": "own_post"}, 400, origin)
        hidden, total = result
        logger.info("community report message=%s total=%s hidden=%s", message_id, total, hidden)
        return _json({"ok": True, "hidden": hidden, "reports": total}, 200, origin)

    async def preflight(request: web.Request) -> web.Response:
        return _json({}, 204, request.headers.get("Origin"))

    routes = [
        ("POST", "/register", register),
        ("GET", "/me", get_me),
        ("POST", "/me", update_me),
        ("POST", "/recovery-code", issue_recovery_code),
        ("POST", "/recover", recover),
        ("GET", "/boards", list_boards),
        ("GET", "/boards/{board}/posts", list_posts),
        ("POST", "/boards/{board}/posts", create_post),
        ("GET", "/posts/{post_id}", get_post),
        ("POST", "/posts/{post_id}/comments", add_comment),
        ("POST", "/posts/{post_id}/like", toggle_like),
        ("POST", "/posts/{post_id}/report", report_post),
        ("GET", "/posts/{post_id}/image", post_image),
        ("GET", "/users/{user_id}/avatar", avatar),
        ("GET", "/rooms", list_rooms),
        ("GET", "/rooms/{room}/messages", list_messages),
        ("POST", "/rooms/{room}/messages", create_message),
        ("POST", "/messages/{message_id}/report", report_message),
        ("GET", "/review", review_list),
        ("POST", "/review", review_action),
    ]
    seen: set[str] = set()
    for method, path, handler in routes:
        full = COMMUNITY_PREFIX + path
        if full not in seen:
            seen.add(full)
            app.router.add_route("OPTIONS", full, preflight)
        app.router.add_route(method, full, handler)
    return app


def add_community_routes(
    app: web.Application,
    store: CommunityStore | None = None,
    admin_token: str = "",
) -> None:
    """يركّب /api/community على تطبيق الويب القائم (نفس المنطق والحدود)."""
    build_community_app(app, store=store, admin_token=admin_token)
