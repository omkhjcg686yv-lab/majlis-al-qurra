"""المجالس — وحدة إضافية: ردود على الرسايل، تفاعلات، وحضور.

موديول مستقل بجانب ``community.py``، بلا أي تعديل على راوت أو جدول قائم:

- التخزين في ملف SQLite منفصل داخل ``/data`` (``community_extras.db``)،
  فيبقى بعد كل إعادة نشر ولا يلمس ``community.db``.
- أسماء أصحاب الردود والتفاعلات تُقرأ من قاعدة المجتمع بالقراءة فقط.
- تسجيله في ``build_app`` داخل ``try/except``: لو وقع لأي سبب، البوت والخدمة
  يقوموا عادي، والروتس الجديدة ترجع 404، والواجهة تقفل الميزات وتشتغل زي دلوقتي.

القراءة عامة (بدون توكن)، والكتابة تحتاج توكن الحساب القائم، والأخطاء كلها
بجسم ``{"ok": false, "error": "..."}`` وبالحالات 400/401/404/429.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiohttp import web

from bot.web.community import (
    COMMUNITY_PREFIX,
    PLATFORM_ORIGIN,
    ROOM_IDS,
    default_db_path,
    hash_token,
)
from bot.web.exam_results import RateLimiter

logger = logging.getLogger(__name__)

REPLY_MAX = 300
CLIENT_ID_MAX = 64
ROOM_MAX = 32
EMOJIS = ("heart", "dua", "star")
MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")  # صيغة شهر الختمة 1448-09

PRESENCE_WINDOW = 70          # ثانية: من عدّى عليه أقل من كده يُعدّ حاضرًا
PRESENCE_MAX_USERS = 100

KHATMA_JUZ = 30               # أجزاء القرآن
KHATMA_RAMADAN = 9            # الشهر الهجري اللي بتتحسب فيه الختمة

# (عدد الطلبات، النافذة بالثواني)
REPLY_LIMIT = (4, 60)
REACT_LIMIT = (30, 60)
PRESENCE_LIMIT = (6, 60)
KHATMA_LIMIT = (10, 60)
READ_LIMIT = (600, 60)
IP_LIMIT = (300, 60)

PAGE_DEFAULT = 30
PAGE_MAX = 100

MAX_BODY = 64 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS replies (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL,
    room       TEXT NOT NULL,
    user_id    INTEGER NOT NULL,
    text       TEXT NOT NULL,
    client_id  TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'visible'
);
CREATE UNIQUE INDEX IF NOT EXISTS replies_client ON replies (user_id, client_id)
    WHERE client_id <> '';
CREATE INDEX IF NOT EXISTS replies_room ON replies (room, id);
CREATE TABLE IF NOT EXISTS reactions (
    message_id INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    room       TEXT NOT NULL,
    emoji      TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    PRIMARY KEY (message_id, user_id)
);
CREATE INDEX IF NOT EXISTS reactions_room ON reactions (room, seq);
CREATE TABLE IF NOT EXISTS presence (
    room      TEXT NOT NULL,
    user_id   INTEGER NOT NULL,
    last_seen TEXT NOT NULL,
    PRIMARY KEY (room, user_id)
);
CREATE TABLE IF NOT EXISTS khatma (
    juz       INTEGER NOT NULL,
    month     TEXT NOT NULL,
    user_id   INTEGER NOT NULL,
    taken_at  TEXT NOT NULL,
    done      INTEGER NOT NULL DEFAULT 0,
    done_at   TEXT,
    PRIMARY KEY (juz, month)
);
CREATE INDEX IF NOT EXISTS khatma_month ON khatma (month, user_id);
CREATE TABLE IF NOT EXISTS counters (
    name  TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
"""


# ── أدوات صغيرة (نفس عُرف community.py) ───────────────────────────────────

def _cors_headers(origin: str | None) -> dict[str, str]:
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


def _cutoff(seconds: int, tz_name: str = "Africa/Cairo") -> str:
    return (datetime.now(_tz(tz_name)) - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _multi_text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    lines = [" ".join(line.split()) for line in value.replace("\r\n", "\n").split("\n")]
    return "\n".join([line for line in lines if line]).strip()[:limit]


def _viewer(request: web.Request) -> str:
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


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ── التقويم الهجري (أم القرى) ─────────────────────────────────────────────
#
# الجدول مولّد من ICU (``islamic-umalqura``) — نفس المصدر اللي متصفح المنصة
# بيحسب بيه التاريخ اللي المستخدم شايفه، فشهر الختمة واللي على الشاشة بيتفقوا.
#
# كل رقم في ``HIJRI_MONTH_MASKS`` = سنة هجرية واحدة: ١٢ بت، البت الأعلى محرم،
# 1 = الشهر ٣٠ يوم و 0 = ٢٩ يوم. ``HIJRI_BASE`` = أول يوم في الجدول.
#
# التوليد والتوسيع: ``node scripts/gen_hijri_table.mjs 1440 1470``
# (السكربت بيتحقق من الجدول ضد ICU يوم بيوم قبل ما يطبعه).

HIJRI_BASE = date(2018, 9, 11)  # ١ محرم ١٤٤٠
HIJRI_FIRST_YEAR = 1440
HIJRI_MONTH_MASKS: tuple[int, ...] = (
    1492, 2778, 1370, 2731, 1429, 1865, 1892,
    2986, 1461, 694, 2646, 3661, 2853, 2898,
    2922, 1453, 686, 2351, 1175, 1611, 1701,
    1708, 2774, 1373, 1181, 2637,
)
HIJRI_LAST_YEAR = HIJRI_FIRST_YEAR + len(HIJRI_MONTH_MASKS) - 1

_hijri_range_warned = False


def _warn_hijri_range(moment: datetime) -> None:
    """تحذير واحد (مش مع كل طلب) إن التاريخ خرج برّه الجدول المولّد."""
    global _hijri_range_warned
    if _hijri_range_warned:
        return
    _hijri_range_warned = True
    logger.error(
        "hijri date %s خارج جدول أم القرى المولّد (%s–%s هـ): الختمة مثبّتة على آخر شهر"
        " مغطّى لحد ما الجدول يتولّد من جديد — node scripts/gen_hijri_table.mjs 1440 %s",
        moment.date(),
        HIJRI_FIRST_YEAR,
        HIJRI_LAST_YEAR,
        HIJRI_LAST_YEAR + 6,
    )


def _hijri_month_len(mask: int, month: int) -> int:
    return 30 if (mask >> (12 - month)) & 1 else 29


def hijri_ymd(moment: datetime | None = None) -> tuple[int, int, int] | None:
    """(سنة، شهر، يوم) هجري من جدول أم القرى، أو ``None`` لو برّه المدى المغطّى.

    مفيش تخمين: التاريخ اللي برّه الجدول بيرجّع ``None`` وبيسجّل تحذير واضح.
    """
    moment = moment or datetime.now(_tz())
    delta = (moment.date() - HIJRI_BASE).days
    if delta < 0:
        _warn_hijri_range(moment)
        return None
    for index, mask in enumerate(HIJRI_MONTH_MASKS):
        if delta < sum(_hijri_month_len(mask, m) for m in range(1, 13)):
            for month in range(1, 13):
                length = _hijri_month_len(mask, month)
                if delta < length:
                    return HIJRI_FIRST_YEAR + index, month, delta + 1
                delta -= length
            return None
        delta -= sum(_hijri_month_len(mask, m) for m in range(1, 13))
    _warn_hijri_range(moment)
    return None


def current_khatma_month(moment: datetime | None = None) -> str:
    """الشهر الهجري الحالي بصيغة ``1448-09`` (الشهر اللي بتتحسب فيه الختمة)."""
    ymd = hijri_ymd(moment)
    if ymd is None:
        return f"{HIJRI_LAST_YEAR:04d}-12"
    year, month, _day = ymd
    return f"{year:04d}-{month:02d}"


# ── قراءة قاعدة المجتمع (بلا كتابة) ───────────────────────────────────────

def _community_connect():
    """اتصال بقاعدة المجتمع للقراءة فقط.

    ``mode=ro`` هو الأصل. قاعدة المجتمع تعمل بـWAL، وسطر التحقق من الحساب قد
    يحتاج في بعض الأنظمة صلاحية على ملف ``-shm``؛ لو رفض SQLite الاتصال
    للقراءة فقط نرجع لاتصال عادي لا يُنفّذ عليه إلا ``SELECT``.
    """
    path = default_db_path()
    if not os.path.exists(path):
        return None
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        logger.debug("read-only connection refused, falling back to select-only", exc_info=True)
        try:
            return sqlite3.connect(path, timeout=2.0)
        except sqlite3.Error:
            return None


def _user_by_token(token: str) -> dict | None:
    if not token:
        return None
    conn = _community_connect()
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT id, name, avatar_v, (avatar IS NOT NULL) FROM users WHERE token_hash = ?",
            (hash_token(token),),
        ).fetchone()
    except sqlite3.Error:
        logger.debug("community token lookup failed", exc_info=True)
        return None
    finally:
        conn.close()
    if row is None:
        return None
    return {
        "id": int(row[0]),
        "name": row[1],
        "avatar": f"{COMMUNITY_PREFIX}/users/{row[0]}/avatar?v={row[2]}" if row[3] else "",
    }


def _authors_for(user_ids) -> dict[int, dict]:
    unique = sorted({int(uid) for uid in user_ids if uid})
    out: dict[int, dict] = {uid: {"id": uid, "name": "عضو", "avatar": ""} for uid in unique}
    if not unique:
        return out
    conn = _community_connect()
    if conn is None:
        return out
    try:
        marks = ",".join("?" for _ in unique)
        rows = conn.execute(
            f"SELECT id, name, avatar_v, (avatar IS NOT NULL) FROM users WHERE id IN ({marks})",
            unique,
        ).fetchall()
        for row in rows:
            out[int(row[0])] = {
                "id": int(row[0]),
                "name": row[1],
                "avatar": (
                    f"{COMMUNITY_PREFIX}/users/{row[0]}/avatar?v={row[2]}" if row[3] else ""
                ),
            }
    except sqlite3.Error:
        logger.debug("community authors lookup failed", exc_info=True)
    finally:
        conn.close()
    return out


def _message_owner(message_id: int) -> int:
    """صاحب الرسالة الأصلية (0 لو مش موجودة) — لصلاحية حذف الردود عليها."""
    conn = _community_connect()
    if conn is None:
        return 0
    try:
        row = conn.execute("SELECT user_id FROM messages WHERE id = ?", (message_id,)).fetchone()
    except sqlite3.Error:
        logger.debug("community message owner lookup failed", exc_info=True)
        return 0
    finally:
        conn.close()
    return 0 if row is None else int(row[0])


def _message_row(message_id: int) -> dict | None:
    """صف الرسالة من قاعدة المجتمع (قراءة فقط): صاحبها وغرفتها وحالتها."""
    conn = _community_connect()
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT id, room, user_id, status FROM messages WHERE id = ?", (message_id,)
        ).fetchone()
    except sqlite3.Error:
        logger.debug("community message lookup failed", exc_info=True)
        return None
    finally:
        conn.close()
    if row is None:
        return None
    return {"id": int(row[0]), "room": str(row[1]), "user_id": int(row[2]), "status": str(row[3])}


def _delete_message_row(message_id: int) -> bool:
    """حذف صف الرسالة نفسه من قاعدة المجتمع.

    ده الاستثناء الوحيد المكتوب على ``community.db`` في الموديول، وبقرار صريح من
    المالك: حذف رسالة لازم يشيلها من القاعدة، وإلا بتفضل ظاهرة لصاحبها في
    ``list_messages`` (اللي بيسمح لصاحبها يشوف غير المرئي). الحذف صلب ومقصود.
    """
    path = default_db_path()
    if not os.path.exists(path):
        return False
    try:
        conn = sqlite3.connect(path, timeout=5.0)
        conn.execute("PRAGMA busy_timeout=5000")
    except sqlite3.Error:
        logger.exception("community write connection failed")
        return False
    try:
        conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        conn.commit()
        return True
    except sqlite3.Error:
        logger.exception("community message delete failed id=%s", message_id)
        return False
    finally:
        conn.close()


def _message_room(message_id: int) -> str | None:
    """غرفة الرسالة إن كانت موجودة وظاهرة، وإلا None."""
    conn = _community_connect()
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT room FROM messages WHERE id = ? AND status = 'visible'", (message_id,)
        ).fetchone()
    except sqlite3.Error:
        logger.debug("community message lookup failed", exc_info=True)
        return None
    finally:
        conn.close()
    return None if row is None else str(row[0])


def _delete_user_everywhere(user_id: int) -> dict | None:
    """حذف مستخدم وكل أثره من القاعدتين. ``None`` لو المستخدم مش موجود.

    بيتشال: الحساب والتوكن وكود الاسترجاع (في ``users``)، رسايله ومنشوراته
    وتعليقاته وإعجاباته وبلاغاته، وكل ردوده وتفاعلاته وحضوره وحجوزات الختمة.
    وبيتشال معاهم كل رد وتفاعل **على** رسايله — رسالة من غير صاحبها معلّقة.
    """
    path = default_db_path()
    if not os.path.exists(path):
        return None
    conn = sqlite3.connect(path, timeout=5.0)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is None:
            return None
        message_ids = [row[0] for row in conn.execute(
            "SELECT id FROM messages WHERE user_id = ?", (user_id,)
        ).fetchall()]
        post_ids = [row[0] for row in conn.execute(
            "SELECT id FROM posts WHERE user_id = ?", (user_id,)
        ).fetchall()]
        conn.execute("DELETE FROM message_reports WHERE message_id IN"
                     " (SELECT id FROM messages WHERE user_id = ?)", (user_id,))
        conn.execute("DELETE FROM messages WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM comments WHERE post_id IN"
                     " (SELECT id FROM posts WHERE user_id = ?)", (user_id,))
        conn.execute("DELETE FROM likes WHERE post_id IN"
                     " (SELECT id FROM posts WHERE user_id = ?)", (user_id,))
        conn.execute("DELETE FROM reports WHERE post_id IN"
                     " (SELECT id FROM posts WHERE user_id = ?)", (user_id,))
        conn.execute("DELETE FROM comments WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM likes WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM reports WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM message_reports WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM posts WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.commit()
        left = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        return {"message_ids": message_ids, "post_ids": post_ids, "users_left": left}
    except sqlite3.Error:
        logger.exception("community user delete failed id=%s", user_id)
        conn.rollback()
        return None
    finally:
        conn.close()


# ── التخزين ───────────────────────────────────────────────────────────────

def default_extras_db_path() -> str:
    """ملف الوحدة الإضافية: بجانب community.db (أي /data في الإنتاج)."""
    override = os.environ.get("COMMUNITY_EXTRAS_DB_PATH", "").strip()
    if override:
        return override
    base = default_db_path()
    parent = os.path.dirname(os.path.abspath(base)) or "."
    return os.path.join(parent, "community_extras.db")


class ExtrasStore:
    """SQLite صغيرة مستقلة: اتصال لكل عملية داخل خيط، وقفل واحد للكتابة."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or default_extras_db_path()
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
            self._ready = True

    async def run(self, work):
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


def _next_seq(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM counters WHERE name = 'seq'").fetchone()
    if row is None:
        conn.execute("INSERT INTO counters (name, value) VALUES ('seq', 1)")
        return 1
    value = int(row[0]) + 1
    conn.execute("UPDATE counters SET value = ? WHERE name = 'seq'", (value,))
    return value


def _reply_dict(row: sqlite3.Row, author: dict, viewer_id: int) -> dict:
    return {
        "id": int(row["id"]),
        "message_id": int(row["message_id"]),
        "room": row["room"],
        "text": row["text"],
        "created_at": row["created_at"],
        "author": author,
        "mine": int(row["user_id"]) == viewer_id,
    }


def _reaction_counts(conn: sqlite3.Connection, message_id: int) -> dict:
    counts = {emoji: 0 for emoji in EMOJIS}
    for row in conn.execute(
        "SELECT emoji, COUNT(*) AS n FROM reactions WHERE message_id = ? AND active = 1"
        " GROUP BY emoji",
        (message_id,),
    ).fetchall():
        if row["emoji"] in counts:
            counts[row["emoji"]] = int(row["n"])
    return counts


def _my_reactions(conn: sqlite3.Connection, message_id: int, user_id: int) -> list[str]:
    return [
        row["emoji"]
        for row in conn.execute(
            "SELECT emoji FROM reactions WHERE message_id = ? AND user_id = ? AND active = 1",
            (message_id, user_id),
        ).fetchall()
    ]


# ── التطبيق ───────────────────────────────────────────────────────────────

def build_extras_app(
    app: web.Application | None = None,
    store: ExtrasStore | None = None,
    admin_token: str = "",
) -> web.Application:
    app = app if app is not None else web.Application(client_max_size=MAX_BODY)
    db = store if store is not None else ExtrasStore()

    ip_limiter = RateLimiter(*IP_LIMIT)
    reply_limiter = RateLimiter(*REPLY_LIMIT)
    react_limiter = RateLimiter(*REACT_LIMIT)
    presence_limiter = RateLimiter(*PRESENCE_LIMIT)
    read_limiter = RateLimiter(*READ_LIMIT)

    async def _body(request: web.Request, origin: str | None):
        if request.content_length and request.content_length > MAX_BODY:
            return None, _json({"ok": False, "error": "too_large"}, 413, origin)
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001 - جسم مشوّه يعني طلب مرفوض
            return None, _json({"ok": False, "error": "invalid"}, 400, origin)
        if not isinstance(payload, dict):
            return None, _json({"ok": False, "error": "invalid"}, 400, origin)
        return payload, None

    async def _me(request: web.Request):
        token = _viewer(request)
        if not token:
            return None
        return await asyncio.to_thread(_user_by_token, token)

    def _guard(request: web.Request, origin: str | None):
        if not ip_limiter.allow(_peer(request)):
            return _json({"ok": False, "error": "busy"}, 429, origin)
        return None

    # ── الردود ────────────────────────────────────────────────────────────

    async def add_reply(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        user = await _me(request)
        if user is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        message_id = _int(request.match_info.get("message_id"))
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        room = _text(payload.get("room"), ROOM_MAX)
        if room and room not in ROOM_IDS:
            return _json({"ok": False, "error": "unknown_room"}, 404, origin)
        text = _multi_text(payload.get("text"), REPLY_MAX)
        if not text:
            return _json({"ok": False, "error": "empty"}, 400, origin)
        client_id = _text(payload.get("client_id"), CLIENT_ID_MAX)
        if not reply_limiter.allow(f"u{user['id']}"):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)
        parent_room = await asyncio.to_thread(_message_room, message_id)
        if parent_room is None:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        room = room or parent_room
        stamp = _stamp()

        def work(conn: sqlite3.Connection):
            if client_id:
                existing = conn.execute(
                    "SELECT * FROM replies WHERE user_id = ? AND client_id = ?",
                    (user["id"], client_id),
                ).fetchone()
                if existing is not None:
                    return existing, False
            cur = conn.execute(
                "INSERT INTO replies (message_id, room, user_id, text, client_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (message_id, room, user["id"], text, client_id, stamp),
            )
            row = conn.execute(
                "SELECT * FROM replies WHERE id = ?", (int(cur.lastrowid),)
            ).fetchone()
            return row, True

        row, created = await db.run(work)
        reply = _reply_dict(row, user, int(user["id"]))
        return _json({"ok": True, "reply": reply}, 201 if created else 200, origin)

    async def list_replies(request: web.Request) -> web.Response:
        """ردود الغرفة.

        بدون ``tail``: من ``since`` (أو ``after``) للأمام — السلوك القديم بالحرف.
        ``tail=1``: آخر ``limit`` رد، بترتيب تصاعدي (الأحدث في الآخر).
        ``before=<id>``: آخر ``limit`` رد أقدم من الـid ده — للسحب لورا.
        """
        origin = request.headers.get("Origin")
        room = request.match_info.get("room", "")
        if room not in ROOM_IDS:
            return _json({"ok": False, "error": "unknown_room"}, 404, origin)
        if not read_limiter.allow(_peer(request)):
            return _json({"ok": False, "error": "busy"}, 429, origin)
        since = max(0, _int(request.query.get("after") or request.query.get("since")))
        before = max(0, _int(request.query.get("before")))
        tail = _text(request.query.get("tail"), 4) == "1"
        limit = max(1, min(_int(request.query.get("limit"), PAGE_DEFAULT), PAGE_MAX))

        def work(conn: sqlite3.Connection):
            if before > 0:
                rows = conn.execute(
                    "SELECT * FROM replies WHERE room = ? AND id < ? AND status = 'visible'"
                    " ORDER BY id DESC LIMIT ?",
                    (room, before, limit),
                ).fetchall()
                rows = list(reversed(rows))
            elif tail:
                rows = conn.execute(
                    "SELECT * FROM replies WHERE room = ? AND status = 'visible'"
                    " ORDER BY id DESC LIMIT ?",
                    (room, limit),
                ).fetchall()
                rows = list(reversed(rows))
            else:
                rows = conn.execute(
                    "SELECT * FROM replies WHERE room = ? AND id > ? AND status = 'visible'"
                    " ORDER BY id ASC LIMIT ?",
                    (room, since, limit),
                ).fetchall()
            first = int(rows[0]["id"]) if rows else 0
            last = int(rows[-1]["id"]) if rows else 0
            has_more = False
            has_older = False
            if rows:
                has_more = conn.execute(
                    "SELECT 1 FROM replies WHERE room = ? AND id > ? AND status = 'visible' LIMIT 1",
                    (room, last),
                ).fetchone() is not None
                has_older = conn.execute(
                    "SELECT 1 FROM replies WHERE room = ? AND id < ? AND status = 'visible' LIMIT 1",
                    (room, first),
                ).fetchone() is not None
            return rows, first, last, has_more, has_older

        rows, first, last, has_more, has_older = await db.run(work)
        authors = await asyncio.to_thread(_authors_for, [row["user_id"] for row in rows])
        replies = [
            _reply_dict(row, authors.get(int(row["user_id"]), {"id": int(row["user_id"]), "name": "عضو", "avatar": ""}), 0)
            for row in rows
        ]
        cursor = last if rows else (before or since)
        return _json(
            {
                "ok": True,
                "room": room,
                "replies": replies,
                "cursor": cursor,
                "has_more": has_more,
                "has_older": has_older,
            },
            200,
            origin,
        )

    async def delete_message(request: web.Request) -> web.Response:
        """حذف رسالة صاحبها: الرسالة + ردودها + تفاعلاتها."""
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        user = await _me(request)
        if user is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        message_id = _int(request.match_info.get("message_id"))
        if message_id <= 0:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        found = await asyncio.to_thread(_message_row, message_id)
        if found is None or found["status"] == "deleted":
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        if found["user_id"] != int(user["id"]):
            return _json({"ok": False, "error": "forbidden"}, 403, origin)

        def work(conn: sqlite3.Connection):
            replies = conn.execute(
                "DELETE FROM replies WHERE message_id = ?", (message_id,)
            ).rowcount
            reactions = conn.execute(
                "DELETE FROM reactions WHERE message_id = ?", (message_id,)
            ).rowcount
            return int(replies), int(reactions)

        replies, reactions = await db.run(work)
        removed = await asyncio.to_thread(_delete_message_row, message_id)
        if not removed:
            return _json({"ok": False, "error": "unavailable"}, 503, origin)
        logger.info(
            "community message deleted id=%s by user=%s replies=%s reactions=%s",
            message_id,
            user["id"],
            replies,
            reactions,
        )
        return _json({"ok": True, "deleted": True, "id": message_id}, 200, origin)

    async def delete_reply(request: web.Request) -> web.Response:
        """حذف ناعم: صاحب الرد أو صاحب الرسالة الأصلية، ويختفي من القراءة فورًا."""
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        user = await _me(request)
        if user is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        reply_id = _int(request.match_info.get("reply_id"))
        if reply_id <= 0:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        row = await db.run(
            lambda conn: conn.execute(
                "SELECT id, message_id, user_id, status FROM replies WHERE id = ?", (reply_id,)
            ).fetchone()
        )
        if row is None or row["status"] != "visible":
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        parent_owner = await asyncio.to_thread(_message_owner, int(row["message_id"]))
        if int(row["user_id"]) != int(user["id"]) and parent_owner != int(user["id"]):
            return _json({"ok": False, "error": "forbidden"}, 403, origin)
        changed = await db.run(
            lambda conn: conn.execute(
                "UPDATE replies SET status = 'deleted' WHERE id = ? AND status = 'visible'",
                (reply_id,),
            ).rowcount
        )
        if not changed:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        return _json({"ok": True, "id": reply_id, "deleted": True}, 200, origin)

    # ── التفاعلات ─────────────────────────────────────────────────────────

    async def toggle_reaction(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        user = await _me(request)
        if user is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        message_id = _int(request.match_info.get("message_id"))
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        emoji = str(payload.get("emoji") or "").strip().lower()
        if emoji not in EMOJIS:
            return _json({"ok": False, "error": "invalid_emoji"}, 400, origin)
        if not react_limiter.allow(f"u{user['id']}"):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)
        room = await asyncio.to_thread(_message_room, message_id)
        if room is None:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        stamp = _stamp()

        def work(conn: sqlite3.Connection):
            existing = conn.execute(
                "SELECT emoji, active FROM reactions WHERE message_id = ? AND user_id = ?",
                (message_id, user["id"]),
            ).fetchone()
            seq = _next_seq(conn)
            if existing is None:
                conn.execute(
                    "INSERT INTO reactions (message_id, user_id, room, emoji, seq, active, created_at)"
                    " VALUES (?, ?, ?, ?, ?, 1, ?)",
                    (message_id, user["id"], room, emoji, seq, stamp),
                )
            elif existing["emoji"] == emoji:
                conn.execute(
                    "UPDATE reactions SET active = ?, seq = ? WHERE message_id = ? AND user_id = ?",
                    (0 if existing["active"] else 1, seq, message_id, user["id"]),
                )
            else:
                conn.execute(
                    "UPDATE reactions SET emoji = ?, active = 1, seq = ?"
                    " WHERE message_id = ? AND user_id = ?",
                    (emoji, seq, message_id, user["id"]),
                )
            return _reaction_counts(conn, message_id), _my_reactions(conn, message_id, user["id"])

        counts, mine = await db.run(work)
        return _json({"ok": True, "counts": counts, "mine": mine}, 200, origin)

    async def list_reactions(request: web.Request) -> web.Response:
        """عدّادات التفاعلات.

        بدون ``tail``: التغييرات اللي بعد ``since`` (السلوك القديم).
        ``tail=1``: آخر ``limit`` رسالة اتغيّرت، الأحدث في الآخر.
        """
        origin = request.headers.get("Origin")
        room = request.match_info.get("room", "")
        if room not in ROOM_IDS:
            return _json({"ok": False, "error": "unknown_room"}, 404, origin)
        if not read_limiter.allow(_peer(request)):
            return _json({"ok": False, "error": "busy"}, 429, origin)
        since = max(0, _int(request.query.get("after") or request.query.get("since")))
        tail = _text(request.query.get("tail"), 4) == "1"
        limit = max(1, min(_int(request.query.get("limit"), PAGE_DEFAULT), PAGE_MAX))

        def work(conn: sqlite3.Connection):
            if tail:
                changed_rows = conn.execute(
                    "SELECT message_id, MAX(seq) AS s FROM reactions WHERE room = ?"
                    " GROUP BY message_id ORDER BY s DESC LIMIT ?",
                    (room, limit),
                ).fetchall()
                changed_rows = list(reversed(changed_rows))
            else:
                changed_rows = conn.execute(
                    "SELECT message_id, MAX(seq) AS s FROM reactions WHERE room = ? AND seq > ?"
                    " GROUP BY message_id ORDER BY s ASC LIMIT ?",
                    (room, since, limit),
                ).fetchall()
            ids = [int(row["message_id"]) for row in changed_rows]
            cursor = since
            if changed_rows:
                cursor = max(int(row["s"]) for row in changed_rows)
            items: list[dict] = []
            if ids:
                marks = ",".join("?" for _ in ids)
                for row in conn.execute(
                    "SELECT message_id, emoji, COUNT(*) AS n FROM reactions"
                    f" WHERE message_id IN ({marks}) AND active = 1 GROUP BY message_id, emoji",
                    ids,
                ).fetchall():
                    items.append(
                        {
                            "message_id": int(row["message_id"]),
                            "emoji": row["emoji"],
                            "count": int(row["n"]),
                        }
                    )
            has_more = False
            has_older = False
            if changed_rows:
                low = min(int(row["s"]) for row in changed_rows)
                has_more = conn.execute(
                    "SELECT 1 FROM reactions WHERE room = ? AND seq > ? LIMIT 1", (room, cursor)
                ).fetchone() is not None
                has_older = conn.execute(
                    "SELECT 1 FROM reactions WHERE room = ? AND seq < ? LIMIT 1", (room, low)
                ).fetchone() is not None
            return items, ids, cursor, has_more, has_older

        items, ids, cursor, has_more, has_older = await db.run(work)
        return _json(
            {
                "ok": True,
                "room": room,
                "reactions": items,
                "changed": ids,
                "cursor": cursor,
                "has_more": has_more,
                "has_older": has_older,
            },
            200,
            origin,
        )

    async def beat_presence(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        user = await _me(request)
        if user is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        room = _text(payload.get("room"), ROOM_MAX) or "general"
        if room not in ROOM_IDS:
            return _json({"ok": False, "error": "unknown_room"}, 404, origin)
        if not presence_limiter.allow(f"u{user['id']}"):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)
        stamp = _stamp()
        cutoff = _cutoff(PRESENCE_WINDOW)

        def work(conn: sqlite3.Connection):
            conn.execute(
                "INSERT INTO presence (room, user_id, last_seen) VALUES (?, ?, ?)"
                " ON CONFLICT(room, user_id) DO UPDATE SET last_seen = excluded.last_seen",
                (room, user["id"], stamp),
            )
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM presence WHERE room = ? AND last_seen >= ?",
                (room, cutoff),
            ).fetchone()
            return int(row["n"])

        count = await db.run(work)
        return _json({"ok": True, "count": count}, 200, origin)

    async def list_presence(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        room = _text(request.query.get("room"), ROOM_MAX) or "general"
        if room not in ROOM_IDS:
            return _json({"ok": False, "error": "unknown_room"}, 404, origin)
        if not read_limiter.allow(_peer(request)):
            return _json({"ok": False, "error": "busy"}, 429, origin)
        cutoff = _cutoff(PRESENCE_WINDOW)

        rows = await db.run(
            lambda conn: conn.execute(
                "SELECT user_id, last_seen FROM presence WHERE room = ? AND last_seen >= ?"
                " ORDER BY last_seen DESC LIMIT ?",
                (room, cutoff, PRESENCE_MAX_USERS),
            ).fetchall()
        )
        authors = await asyncio.to_thread(_authors_for, [row["user_id"] for row in rows])
        users = [
            {
                "id": int(row["user_id"]),
                "name": authors.get(int(row["user_id"]), {}).get("name", "عضو"),
            }
            for row in rows
        ]
        return _json({"ok": True, "count": len(users), "users": users}, 200, origin)

    # ── ختمة المنصة ───────────────────────────────────────────────────────

    khatma_limiter = RateLimiter(*KHATMA_LIMIT)

    def _khatma_state(conn: sqlite3.Connection, month: str):
        rows = conn.execute(
            "SELECT juz, user_id, taken_at, done, done_at FROM khatma WHERE month = ?"
            " ORDER BY juz ASC",
            (month,),
        ).fetchall()
        return rows

    async def get_khatma(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        if not read_limiter.allow(_peer(request)):
            return _json({"ok": False, "error": "busy"}, 429, origin)
        month = await asyncio.to_thread(current_khatma_month)
        rows = await db.run(lambda conn: _khatma_state(conn, month))
        authors = await asyncio.to_thread(_authors_for, [row["user_id"] for row in rows])
        taken = [
            {
                "juz": int(row["juz"]),
                "user": authors.get(
                    int(row["user_id"]), {"id": int(row["user_id"]), "name": "عضو", "avatar": ""}
                ),
                "done": bool(row["done"]),
                "done_at": row["done_at"] or "",
            }
            for row in rows
        ]
        done_count = sum(1 for row in rows if row["done"])
        return _json(
            {
                "ok": True,
                "total": KHATMA_JUZ,
                "taken": taken,
                "done_count": done_count,
                "month": month,
            },
            200,
            origin,
        )

    async def take_khatma(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        user = await _me(request)
        if user is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        juz = _int(payload.get("juz"))
        if not 1 <= juz <= KHATMA_JUZ:
            return _json({"ok": False, "error": "invalid_juz"}, 400, origin)
        if not khatma_limiter.allow(f"u{user['id']}"):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)
        month = await asyncio.to_thread(current_khatma_month)
        stamp = _stamp()

        def work(conn: sqlite3.Connection) -> bool:
            # جملة واحدة: القيد UNIQUE(juz, month) هو الحكم، ومفيش قراية-ثم-كتابة.
            # لو الجزء محجوز لحد تاني، شرط WHERE بيمنع التحديث و rowcount = 0.
            cur = conn.execute(
                "INSERT INTO khatma (juz, month, user_id, taken_at, done, done_at)"
                " VALUES (?, ?, ?, ?, 0, NULL)"
                " ON CONFLICT(juz, month) DO UPDATE SET"
                "   user_id = excluded.user_id, taken_at = excluded.taken_at,"
                "   done = 0, done_at = NULL"
                " WHERE khatma.user_id = excluded.user_id",
                (juz, month, user["id"], stamp),
            )
            if cur.rowcount == 0:
                return False
            # حجز واحد لكل مستخدم: الجزء الجديد يلغي حجزه السابق في نفس الشهر
            conn.execute(
                "DELETE FROM khatma WHERE month = ? AND user_id = ? AND juz <> ?",
                (month, user["id"], juz),
            )
            return True

        taken = await db.run(work)
        if not taken:
            return _json({"ok": False, "error": "taken"}, 409, origin)
        return _json({"ok": True, "juz": juz, "month": month}, 200, origin)

    async def mark_khatma_done(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        user = await _me(request)
        if user is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        juz = _int(payload.get("juz"))
        if not 1 <= juz <= KHATMA_JUZ:
            return _json({"ok": False, "error": "invalid_juz"}, 400, origin)
        if not khatma_limiter.allow(f"u{user['id']}"):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)
        month = await asyncio.to_thread(current_khatma_month)
        stamp = _stamp()

        changed = await db.run(
            lambda conn: conn.execute(
                "UPDATE khatma SET done = 1, done_at = ?"
                " WHERE juz = ? AND month = ? AND user_id = ?",
                (stamp, juz, month, user["id"]),
            ).rowcount
        )
        if not changed:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        return _json(
            {"ok": True, "juz": juz, "month": month, "done": True, "done_at": stamp}, 200, origin
        )

    async def release_khatma(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        blocked = _guard(request, origin)
        if blocked is not None:
            return blocked
        user = await _me(request)
        if user is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        payload, error = await _body(request, origin)
        if error is not None:
            return error
        juz = _int(payload.get("juz"))
        if not 1 <= juz <= KHATMA_JUZ:
            return _json({"ok": False, "error": "invalid_juz"}, 400, origin)
        if not khatma_limiter.allow(f"u{user['id']}"):
            return _json({"ok": False, "error": "slow_down"}, 429, origin)
        month = await asyncio.to_thread(current_khatma_month)

        removed = await db.run(
            lambda conn: conn.execute(
                "DELETE FROM khatma WHERE juz = ? AND month = ? AND user_id = ?",
                (juz, month, user["id"]),
            ).rowcount
        )
        if not removed:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        return _json({"ok": True, "juz": juz, "month": month, "released": True}, 200, origin)

    async def khatma_certificate(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        user = await _me(request)
        if user is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        asked = _text(request.query.get("month"), 7)
        if asked:
            if not MONTH_RE.match(asked):
                return _json({"ok": False, "error": "invalid_month"}, 400, origin)
            month = asked
        else:
            month = await asyncio.to_thread(current_khatma_month)

        def work(conn: sqlite3.Connection):
            row = conn.execute(
                "SELECT juz, done_at FROM khatma WHERE month = ? AND user_id = ? AND done = 1"
                " ORDER BY done_at DESC LIMIT 1",
                (month, user["id"]),
            ).fetchone()
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM khatma WHERE month = ? AND done = 1", (month,)
            ).fetchone()
            return row, int(total["n"])

        row, done_count = await db.run(work)
        if row is None:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        return _json(
            {
                "ok": True,
                "name": user["name"],
                "juz": int(row["juz"]),
                "month": month,
                "done_count": done_count,
                "done_at": row["done_at"] or "",
            },
            200,
            origin,
        )

    async def khatma_months(request: web.Request) -> web.Response:
        """شهور المستخدم اللي فيها أجزاء مخلَّصة — عشان الشهادة تفضل متاحة بعد القلبة."""
        origin = request.headers.get("Origin")
        user = await _me(request)
        if user is None:
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)

        def work(conn: sqlite3.Connection):
            rows = conn.execute(
                "SELECT month, juz, done_at FROM khatma"
                " WHERE user_id = ? AND done = 1"
                " ORDER BY month DESC, done_at DESC",
                (user["id"],),
            ).fetchall()
            months: dict[str, dict] = {}
            for row in rows:
                item = months.get(row["month"])
                if item is None:
                    item = {
                        "month": row["month"],
                        "done_count": 0,
                        "last_juz": int(row["juz"]),
                        "last_done_at": row["done_at"] or "",
                    }
                    months[row["month"]] = item
                item["done_count"] += 1
            return list(months.values())

        months = await db.run(work)
        return _json({"ok": True, "months": months}, 200, origin)

    # ── إشراف المالك (ضيّق بالقصد) ────────────────────────────────────────
    # مسار إشراف واحد فقط: حذف رد. لا حذف مستخدمين ولا تعديل منشورات.
    # المصادقة بسرّ القراءة نفسه (read_token) اللي بيستخدمه /review.

    async def admin_delete_message(request: web.Request) -> web.Response:
        """إشراف المالك: حذف رسالة أي حد (نفس سرّ القراءة)."""
        origin = request.headers.get("Origin")
        supplied = _viewer(request)
        if not admin_token or not supplied or not secrets.compare_digest(supplied, admin_token):
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        message_id = _int(request.match_info.get("message_id"))
        if message_id <= 0:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        found = await asyncio.to_thread(_message_row, message_id)
        if found is None:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        await db.run(
            lambda conn: (
                conn.execute("DELETE FROM replies WHERE message_id = ?", (message_id,)),
                conn.execute("DELETE FROM reactions WHERE message_id = ?", (message_id,)),
            )
        )
        removed = await asyncio.to_thread(_delete_message_row, message_id)
        if not removed:
            return _json({"ok": False, "error": "unavailable"}, 503, origin)
        logger.info("admin deleted community message id=%s", message_id)
        return _json({"ok": True, "deleted": True, "id": message_id}, 200, origin)

    async def admin_delete_reply(request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        supplied = _viewer(request)
        if not admin_token or not supplied or not secrets.compare_digest(supplied, admin_token):
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        reply_id = _int(request.match_info.get("reply_id"))
        if reply_id <= 0:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        row = await db.run(
            lambda conn: conn.execute(
                "SELECT id, status FROM replies WHERE id = ?", (reply_id,)
            ).fetchone()
        )
        if row is None or row["status"] != "visible":
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        await db.run(
            lambda conn: conn.execute(
                "UPDATE replies SET status = 'deleted' WHERE id = ?", (reply_id,)
            )
        )
        logger.info("admin deleted community reply id=%s", reply_id)
        return _json({"ok": True, "id": reply_id, "deleted": True}, 200, origin)

    async def admin_stats(request: web.Request) -> web.Response:
        """إشراف المالك: أعداد سريعة. بسرّ القراءة، ومفيش أي بيانات شخصية."""
        origin = request.headers.get("Origin")
        supplied = _viewer(request)
        if not admin_token or not supplied or not secrets.compare_digest(supplied, admin_token):
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)

        def community_counts():
            conn = _community_connect()
            if conn is None:
                return {}
            try:
                return {
                    "users": int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]),
                    "messages": int(conn.execute(
                        "SELECT COUNT(*) FROM messages WHERE status = 'visible'"
                    ).fetchone()[0]),
                    "posts": int(conn.execute(
                        "SELECT COUNT(*) FROM posts WHERE status = 'visible'"
                    ).fetchone()[0]),
                }
            except sqlite3.Error:
                logger.debug("community stats failed", exc_info=True)
                return {}
            finally:
                conn.close()

        month = await asyncio.to_thread(current_khatma_month)

        def extras_counts(conn: sqlite3.Connection):
            return {
                "replies": int(conn.execute(
                    "SELECT COUNT(*) FROM replies WHERE status = 'visible'"
                ).fetchone()[0]),
                "reactions": int(conn.execute(
                    "SELECT COUNT(*) FROM reactions WHERE active = 1"
                ).fetchone()[0]),
                "khatma_taken": int(conn.execute(
                    "SELECT COUNT(*) FROM khatma WHERE month = ?", (month,)
                ).fetchone()[0]),
                "khatma_done": int(conn.execute(
                    "SELECT COUNT(*) FROM khatma WHERE month = ? AND done = 1", (month,)
                ).fetchone()[0]),
            }

        payload = await asyncio.to_thread(community_counts)
        payload.update(await db.run(extras_counts))
        payload.update({"ok": True, "month": month})
        return _json(payload, 200, origin)

    async def admin_delete_user(request: web.Request) -> web.Response:
        """إشراف المالك: حذف حساب وكل أثره. بسرّ القراءة، مش بتوكن المستخدم."""
        origin = request.headers.get("Origin")
        supplied = _viewer(request)
        if not admin_token or not supplied or not secrets.compare_digest(supplied, admin_token):
            return _json({"ok": False, "error": "unauthorized"}, 401, origin)
        user_id = _int(request.match_info.get("user_id"))
        if user_id <= 0:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        found = await asyncio.to_thread(_delete_user_everywhere, user_id)
        if found is None:
            return _json({"ok": False, "error": "not_found"}, 404, origin)
        message_ids = found["message_ids"]

        def work(conn: sqlite3.Connection):
            marks = ",".join("?" for _ in message_ids)
            if message_ids:
                conn.execute(f"DELETE FROM replies WHERE message_id IN ({marks})", message_ids)
                conn.execute(f"DELETE FROM reactions WHERE message_id IN ({marks})", message_ids)
            conn.execute("DELETE FROM replies WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM reactions WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM presence WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM khatma WHERE user_id = ?", (user_id,))

        await db.run(work)
        logger.info(
            "admin deleted community user id=%s messages=%s posts=%s",
            user_id,
            len(message_ids),
            len(found["post_ids"]),
        )
        return _json(
            {
                "ok": True,
                "deleted": True,
                "id": user_id,
                "messages": len(message_ids),
                "posts": len(found["post_ids"]),
                "users_left": found["users_left"],
            },
            200,
            origin,
        )

    async def preflight(request: web.Request) -> web.Response:
        return _json({}, 204, request.headers.get("Origin"))

    routes = [
        ("POST", "/messages/{message_id}/reply", add_reply),
        ("POST", "/messages/{message_id}/delete", delete_message),
        ("POST", "/replies/{reply_id}/delete", delete_reply),
        ("GET", "/rooms/{room}/replies", list_replies),
        ("POST", "/messages/{message_id}/react", toggle_reaction),
        ("GET", "/rooms/{room}/reactions", list_reactions),
        ("POST", "/presence", beat_presence),
        ("GET", "/presence", list_presence),
        ("GET", "/khatma", get_khatma),
        ("POST", "/khatma/take", take_khatma),
        ("POST", "/khatma/done", mark_khatma_done),
        ("POST", "/khatma/release", release_khatma),
        ("GET", "/khatma/certificate", khatma_certificate),
        ("GET", "/khatma/months", khatma_months),
    ]
    seen: set[str] = set()
    for method, path, handler in routes:
        full = COMMUNITY_PREFIX + path
        if full not in seen:
            seen.add(full)
            app.router.add_route("OPTIONS", full, preflight)
        app.router.add_route(method, full, handler)

    # مسار الإشراف برّه بادئة المجتمع، بمسار كامل وميثود واحدة
    admin_path = "/admin/community/replies/{reply_id}/delete"
    app.router.add_route("OPTIONS", admin_path, preflight)
    app.router.add_route("POST", admin_path, admin_delete_reply)
    admin_msg_path = "/admin/community/messages/{message_id}/delete"
    app.router.add_route("OPTIONS", admin_msg_path, preflight)
    app.router.add_route("POST", admin_msg_path, admin_delete_message)
    stats_path = "/admin/community/stats"
    app.router.add_route("OPTIONS", stats_path, preflight)
    app.router.add_route("GET", stats_path, admin_stats)
    admin_user_path = "/admin/community/users/{user_id}/delete"
    app.router.add_route("OPTIONS", admin_user_path, preflight)
    app.router.add_route("POST", admin_user_path, admin_delete_user)
    return app


def add_community_extras_routes(
    app: web.Application,
    store: ExtrasStore | None = None,
    admin_token: str = "",
) -> None:
    """يركّب ردود المجالس وتفاعلاته وحضوره على تطبيق الويب القائم."""
    build_extras_app(app, store=store, admin_token=admin_token)
