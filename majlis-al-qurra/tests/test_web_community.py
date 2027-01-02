"""المجالس: حساب بتوكن، منشورات وتعليقات وإعجاب، بلاغ يخفي المنشور، وحدود الطلبات."""
from __future__ import annotations

import base64
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer

from bot.web import community

ORIGIN = {"Origin": community.PLATFORM_ORIGIN}
FOREIGN = {"Origin": "https://example.com"}
ADMIN = "secret-admin-token"
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(
    b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
).decode()


@pytest.fixture
def store(tmp_path, monkeypatch) -> community.CommunityStore:
    path = tmp_path / "community.db"
    monkeypatch.setenv("COMMUNITY_DB_PATH", str(path))
    return community.CommunityStore(str(path))


async def _client(store, admin: str = ADMIN) -> TestClient:
    app = community.build_community_app(store=store, admin_token=admin)
    return TestClient(TestServer(app))


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, name: str = "عمر", avatar: str | None = None) -> dict:
    payload = {"name": name}
    if avatar:
        payload["avatar"] = avatar
    resp = await client.post("/api/community/register", json=payload, headers=ORIGIN)
    assert resp.status == 201, await resp.text()
    return await resp.json()


# ── أدوات نقية ────────────────────────────────────────────────────────────

def test_parse_image_accepts_png_and_rejects_junk():
    parsed = community.parse_image(PNG_DATA_URL, 10_000)
    assert parsed is not None
    raw, kind = parsed
    assert kind == "image/png" and raw.startswith(b"\x89PNG")

    assert community.parse_image("data:image/png;base64,bm90LWEtcG5n", 10_000) is None
    assert community.parse_image("http://example.com/a.png", 10_000) is None
    assert community.parse_image(None, 10_000) is None
    assert community.parse_image(PNG_DATA_URL, 10) is None


def test_text_helpers_collapse_and_limit():
    assert community._text("  عمر   أحمد ", 24) == "عمر أحمد"
    assert community._text(None, 24) == ""
    assert community._multi_text("سطر\n\nسطر  تاني", 100) == "سطر\nسطر تاني"
    assert community._multi_text("ا" * 900, 600) == "ا" * 600


def test_board_list_is_fixed_and_complete():
    ids = [b["id"] for b in community.BOARDS]
    assert ids == list(community.BOARD_IDS)
    assert {"quran", "hadith", "tafsir", "ilm", "arabic", "questions", "competitions"} == set(ids)


# ── الحساب ────────────────────────────────────────────────────────────────

async def test_register_returns_token_and_serves_avatar(store):
    async with await _client(store) as client:
        data = await _register(client, "عمر", PNG_DATA_URL)
        token = data["token"]
        assert data["user"]["name"] == "عمر"
        assert data["user"]["avatar"].startswith("/api/community/users/")

        me = await client.get("/api/community/me", headers={**ORIGIN, **_auth(token)})
        assert me.status == 200
        body = await me.json()
        assert body["user"]["name"] == "عمر"

        pic = await client.get(body["user"]["avatar"])
        assert pic.status == 200
        assert pic.headers["Content-Type"].startswith("image/png")
        assert (await pic.read()).startswith(b"\x89PNG")


async def test_register_rejects_short_name_and_bad_avatar(store):
    async with await _client(store) as client:
        short = await client.post("/api/community/register", json={"name": "ع"}, headers=ORIGIN)
        assert short.status == 400
        bad = await client.post(
            "/api/community/register",
            json={"name": "عمر", "avatar": "data:image/png;base64,bm90"},
            headers=ORIGIN,
        )
        assert bad.status == 400


async def test_me_requires_valid_token(store):
    async with await _client(store) as client:
        none = await client.get("/api/community/me", headers=ORIGIN)
        assert none.status == 401
        wrong = await client.get("/api/community/me", headers={**ORIGIN, **_auth("nope")})
        assert wrong.status == 401


async def test_update_name_keeps_token(store):
    async with await _client(store) as client:
        token = (await _register(client, "عمر"))["token"]
        resp = await client.post(
            "/api/community/me", json={"name": "عمر أحمد"}, headers={**ORIGIN, **_auth(token)}
        )
        assert resp.status == 200
        assert (await resp.json())["user"]["name"] == "عمر أحمد"


# ── CORS ──────────────────────────────────────────────────────────────────

async def test_cors_is_platform_origin_only(store):
    async with await _client(store) as client:
        ok = await client.options("/api/community/boards", headers=ORIGIN)
        assert ok.status == 204
        assert ok.headers["Access-Control-Allow-Origin"] == community.PLATFORM_ORIGIN

        foreign = await client.options("/api/community/boards", headers=FOREIGN)
        assert "Access-Control-Allow-Origin" not in foreign.headers

        boards = await client.get("/api/community/boards", headers=FOREIGN)
        assert "Access-Control-Allow-Origin" not in boards.headers


# ── المنشورات والتعليقات والإعجاب ────────────────────────────────────────

async def test_boards_list_has_counts(store):
    async with await _client(store) as client:
        token = (await _register(client))["token"]
        await client.post(
            "/api/community/boards/quran/posts",
            json={"text": "أول منشور"},
            headers={**ORIGIN, **_auth(token)},
        )
        boards = await (await client.get("/api/community/boards", headers=ORIGIN)).json()
        counts = {b["id"]: b["posts"] for b in boards["boards"]}
        assert counts["quran"] == 1 and counts["hadith"] == 0


async def test_post_comment_and_like_round_trip(store):
    async with await _client(store) as client:
        author = (await _register(client, "عمر"))["token"]
        reader = (await _register(client, "سارة"))["token"]

        created = await client.post(
            "/api/community/boards/hadith/posts",
            json={"text": "حديث عن بر الوالدين", "image": PNG_DATA_URL},
            headers={**ORIGIN, **_auth(author)},
        )
        assert created.status == 201
        post = (await created.json())["post"]
        assert post["text"] == "حديث عن بر الوالدين"
        assert post["image"].endswith("/image")
        assert post["mine"] is True

        image = await client.get(post["image"])
        assert image.status == 200 and image.headers["Content-Type"].startswith("image/png")

        comment = await client.post(
            f"/api/community/posts/{post['id']}/comments",
            json={"text": "جزاك الله خيرًا"},
            headers={**ORIGIN, **_auth(reader)},
        )
        assert comment.status == 201
        assert (await comment.json())["comment"]["author"]["name"] == "سارة"

        like = await client.post(
            f"/api/community/posts/{post['id']}/like", json={}, headers={**ORIGIN, **_auth(reader)}
        )
        assert (await like.json()) == {"ok": True, "liked": True, "likes": 1}
        unlike = await client.post(
            f"/api/community/posts/{post['id']}/like", json={}, headers={**ORIGIN, **_auth(reader)}
        )
        assert (await unlike.json())["likes"] == 0

        detail = await (
            await client.get(f"/api/community/posts/{post['id']}", headers={**ORIGIN, **_auth(reader)})
        ).json()
        assert detail["post"]["comments"] == 1
        assert detail["comments"][0]["text"] == "جزاك الله خيرًا"


async def test_writing_requires_token(store):
    async with await _client(store) as client:
        resp = await client.post(
            "/api/community/boards/quran/posts", json={"text": "من غير حساب"}, headers=ORIGIN
        )
        assert resp.status == 401


async def test_empty_post_and_unknown_board_are_rejected(store):
    async with await _client(store) as client:
        token = (await _register(client))["token"]
        empty = await client.post(
            "/api/community/boards/quran/posts",
            json={"text": "   "},
            headers={**ORIGIN, **_auth(token)},
        )
        assert empty.status == 400
        unknown = await client.post(
            "/api/community/boards/nope/posts",
            json={"text": "منشور"},
            headers={**ORIGIN, **_auth(token)},
        )
        assert unknown.status == 404


async def test_paging_is_newest_first(store):
    async with await _client(store) as client:
        token = (await _register(client))["token"]
        for i in range(3):
            await client.post(
                "/api/community/boards/questions/posts",
                json={"text": f"سؤال {i}"},
                headers={**ORIGIN, **_auth(token)},
            )
        first = await (
            await client.get("/api/community/boards/questions/posts?limit=2", headers=ORIGIN)
        ).json()
        assert [p["text"] for p in first["posts"]] == ["سؤال 2", "سؤال 1"]
        assert first["has_more"] is True

        second = await (
            await client.get(
                f"/api/community/boards/questions/posts?limit=2&before={first['next_before']}",
                headers=ORIGIN,
            )
        ).json()
        assert [p["text"] for p in second["posts"]] == ["سؤال 0"]
        assert second["has_more"] is False


async def test_post_rate_limit(store):
    async with await _client(store) as client:
        token = (await _register(client))["token"]
        codes = []
        for i in range(4):
            resp = await client.post(
                "/api/community/boards/ilm/posts",
                json={"text": f"فائدة {i}"},
                headers={**ORIGIN, **_auth(token)},
            )
            codes.append(resp.status)
        assert codes == [201, 201, 201, 429]


# ── الإشراف ───────────────────────────────────────────────────────────────

async def test_two_reports_hide_post_until_review(store):
    async with await _client(store) as client:
        author = (await _register(client, "عمر"))["token"]
        first = (await _register(client, "سارة"))["token"]
        second = (await _register(client, "خالد"))["token"]
        stranger = (await _register(client, "منى"))["token"]

        post = (
            await (
                await client.post(
                    "/api/community/boards/arabic/posts",
                    json={"text": "كلام مسيء"},
                    headers={**ORIGIN, **_auth(author)},
                )
            ).json()
        )["post"]

        one = await client.post(
            f"/api/community/posts/{post['id']}/report",
            json={"reason": "سب"},
            headers={**ORIGIN, **_auth(first)},
        )
        assert (await one.json())["hidden"] is False

        two = await client.post(
            f"/api/community/posts/{post['id']}/report",
            json={"reason": "سب"},
            headers={**ORIGIN, **_auth(second)},
        )
        assert (await two.json())["hidden"] is True

        listing = await (
            await client.get("/api/community/boards/arabic/posts", headers={**ORIGIN, **_auth(stranger)})
        ).json()
        assert listing["posts"] == []

        mine = await (
            await client.get("/api/community/boards/arabic/posts", headers={**ORIGIN, **_auth(author)})
        ).json()
        assert mine["posts"][0]["hidden"] is True

        hidden_detail = await client.get(
            f"/api/community/posts/{post['id']}", headers={**ORIGIN, **_auth(stranger)}
        )
        assert hidden_detail.status == 404


async def test_author_cannot_report_own_post(store):
    async with await _client(store) as client:
        token = (await _register(client))["token"]
        post = (
            await (
                await client.post(
                    "/api/community/boards/quran/posts",
                    json={"text": "منشوري"},
                    headers={**ORIGIN, **_auth(token)},
                )
            ).json()
        )["post"]
        resp = await client.post(
            f"/api/community/posts/{post['id']}/report", json={}, headers={**ORIGIN, **_auth(token)}
        )
        assert resp.status == 400


async def test_owner_review_keeps_or_removes(store):
    async with await _client(store) as client:
        author = (await _register(client, "عمر"))["token"]
        a = (await _register(client, "سارة"))["token"]
        b = (await _register(client, "خالد"))["token"]
        post = (
            await (
                await client.post(
                    "/api/community/boards/tafsir/posts",
                    json={"text": "منشور مبلَّغ عنه"},
                    headers={**ORIGIN, **_auth(author)},
                )
            ).json()
        )["post"]
        for token in (a, b):
            await client.post(
                f"/api/community/posts/{post['id']}/report", json={}, headers={**ORIGIN, **_auth(token)}
            )

        denied = await client.get("/api/community/review", headers=ORIGIN)
        assert denied.status == 401
        wrong = await client.get("/api/community/review", headers={**ORIGIN, **_auth(author)})
        assert wrong.status == 401

        listed = await (
            await client.get("/api/community/review", headers={**ORIGIN, **_auth(ADMIN)})
        ).json()
        assert [p["id"] for p in listed["posts"]] == [post["id"]]
        assert listed["posts"][0]["reports"] == 2

        kept = await client.post(
            "/api/community/review",
            json={"post_id": post["id"], "action": "keep"},
            headers={**ORIGIN, **_auth(ADMIN)},
        )
        assert (await kept.json())["status"] == "visible"

        visible = await (
            await client.get("/api/community/boards/tafsir/posts", headers=ORIGIN)
        ).json()
        assert [p["id"] for p in visible["posts"]] == [post["id"]]

        removed = await client.post(
            "/api/community/review",
            json={"post_id": post["id"], "action": "remove"},
            headers={**ORIGIN, **_auth(ADMIN)},
        )
        assert (await removed.json())["status"] == "removed"
        gone = await client.get(f"/api/community/posts/{post['id']}", headers=ORIGIN)
        assert gone.status == 404

# ── غرف المحادثة ─────────────────────────────────────────────────────────

async def _send(client, token: str, text: str, room: str = "general"):
    return await client.post(
        f"/api/community/rooms/{room}/messages",
        json={"text": text},
        headers={**ORIGIN, **_auth(token)},
    )


async def test_rooms_list_shows_general_room(store):
    async with await _client(store) as client:
        data = await (await client.get("/api/community/rooms", headers=ORIGIN)).json()
        assert data["ok"] is True
        assert [r["id"] for r in data["rooms"]] == ["general"]
        assert data["rooms"][0]["messages"] == 0
        assert data["rooms"][0]["last"] is None


async def test_message_cursor_returns_only_new_and_never_repeats(store):
    async with await _client(store) as client:
        first = (await _register(client, "عمر"))["token"]
        second = (await _register(client, "سارة"))["token"]

        sent = await _send(client, first, "السلام عليكم")
        assert sent.status == 201
        message = (await sent.json())["message"]
        assert message["mine"] is True and message["text"] == "السلام عليكم"

        opening = await (
            await client.get("/api/community/rooms/general/messages", headers=ORIGIN)
        ).json()
        assert [m["text"] for m in opening["messages"]] == ["السلام عليكم"]
        cursor = opening["cursor"]
        assert cursor == message["id"]

        await _send(client, second, "وعليكم السلام")
        fresh = await (
            await client.get(
                f"/api/community/rooms/general/messages?after={cursor}", headers=ORIGIN
            )
        ).json()
        assert [m["text"] for m in fresh["messages"]] == ["وعليكم السلام"]
        assert fresh["cursor"] > cursor

        again = await (
            await client.get(
                f"/api/community/rooms/general/messages?after={fresh['cursor']}", headers=ORIGIN
            )
        ).json()
        assert again["messages"] == []
        assert again["cursor"] == fresh["cursor"]


async def test_room_keeps_only_last_fifty(store):
    async with await _client(store) as client:
        token = (await _register(client))["token"]
        stamp = community._stamp()

        def bulk(conn):
            for i in range(60):
                conn.execute(
                    "INSERT INTO messages (room, user_id, text, created_at, status)"
                    " VALUES ('general', 1, ?, ?, 'visible')",
                    (f"رسالة {i}", stamp),
                )

        await store.run(bulk)
        data = await (
            await client.get("/api/community/rooms/general/messages", headers=ORIGIN)
        ).json()
        assert len(data["messages"]) == community.CHAT_PAGE_DEFAULT
        assert data["messages"][0]["text"] == "رسالة 10"
        assert data["messages"][-1]["text"] == "رسالة 59"
        assert data["cursor"] == data["messages"][-1]["id"]


async def test_message_rate_limit_is_three_seconds(store):
    async with await _client(store) as client:
        token = (await _register(client))["token"]
        assert (await _send(client, token, "أول رسالة")).status == 201
        assert (await _send(client, token, "تاني رسالة بسرعة")).status == 429


async def test_messages_need_account_and_known_room(store):
    async with await _client(store) as client:
        token = (await _register(client))["token"]
        anon = await client.post(
            "/api/community/rooms/general/messages", json={"text": "من غير حساب"}, headers=ORIGIN
        )
        assert anon.status == 401
        unknown = await _send(client, token, "في غرفة مش موجودة", room="nope")
        assert unknown.status == 404
        empty = await _send(client, token, "   ")
        assert empty.status == 400


async def test_two_reports_hide_message_until_review(store):
    async with await _client(store) as client:
        author = (await _register(client, "عمر"))["token"]
        first = (await _register(client, "سارة"))["token"]
        second = (await _register(client, "خالد"))["token"]
        stranger = (await _register(client, "منى"))["token"]

        message = (await (await _send(client, author, "كلام وحش")).json())["message"]

        one = await client.post(
            f"/api/community/messages/{message['id']}/report", json={}, headers={**ORIGIN, **_auth(first)}
        )
        assert (await one.json())["hidden"] is False
        two = await client.post(
            f"/api/community/messages/{message['id']}/report", json={}, headers={**ORIGIN, **_auth(second)}
        )
        assert (await two.json())["hidden"] is True

        seen = await (
            await client.get("/api/community/rooms/general/messages", headers={**ORIGIN, **_auth(stranger)})
        ).json()
        assert seen["messages"] == []

        mine = await (
            await client.get("/api/community/rooms/general/messages", headers={**ORIGIN, **_auth(author)})
        ).json()
        assert mine["messages"][0]["hidden"] is True

        review = await (
            await client.get("/api/community/review", headers={**ORIGIN, **_auth(ADMIN)})
        ).json()
        assert [m["id"] for m in review["messages"]] == [message["id"]]
        assert review["messages"][0]["kind"] == "message"
        assert review["messages"][0]["reports"] == 2

        kept = await client.post(
            "/api/community/review",
            json={"kind": "message", "id": message["id"], "action": "keep"},
            headers={**ORIGIN, **_auth(ADMIN)},
        )
        assert (await kept.json())["status"] == "visible"
        back = await (
            await client.get("/api/community/rooms/general/messages", headers={**ORIGIN, **_auth(stranger)})
        ).json()
        assert [m["id"] for m in back["messages"]] == [message["id"]]

        removed = await client.post(
            "/api/community/review",
            json={"kind": "message", "id": message["id"], "action": "remove"},
            headers={**ORIGIN, **_auth(ADMIN)},
        )
        assert (await removed.json())["status"] == "removed"
        gone = await (
            await client.get("/api/community/rooms/general/messages", headers=ORIGIN)
        ).json()
        assert gone["messages"] == []


async def test_author_cannot_report_own_message(store):
    async with await _client(store) as client:
        token = (await _register(client))["token"]
        message = (await (await _send(client, token, "رسالتي")).json())["message"]
        resp = await client.post(
            f"/api/community/messages/{message['id']}/report",
            json={},
            headers={**ORIGIN, **_auth(token)},
        )
        assert resp.status == 400


async def test_chat_reads_survive_shared_ip_traffic(store):
    """الغرفة بتتقرأ كل ثواني، وأحيانًا عشرات المستخدمين على نفس عنوان الشبكة.

    لازم القراءة تعدّي فوق سقف الـ١٥٠/دقيقة العام (اللي لسه بيحكم الكتابة).
    """
    async with await _client(store) as client:
        token = (await _register(client))["token"]
        await _send(client, token, "رسالة واحدة")

        codes = []
        for _ in range(160):
            resp = await client.get("/api/community/rooms/general/messages", headers=ORIGIN)
            codes.append(resp.status)
        assert set(codes) == {200}, codes[-5:]
        assert community.CHAT_READ_LIMIT[0] > community.IP_LIMIT[0]


# ── كود استرجاع الحساب ────────────────────────────────────────────────────

def test_recovery_code_shape_and_normalization():
    code = community.new_recovery_code()
    assert len(code) == community.RECOVERY_LEN
    assert set(code) <= set(community.RECOVERY_ALPHABET)
    shown = community.format_recovery_code(code)
    assert shown.count("-") == 2
    assert len(shown) == community.RECOVERY_LEN + 2
    # نفس الكود بأي شكل كتابة يوصل لنفس الناتج
    assert community.normalize_recovery_code(shown) == code
    assert community.normalize_recovery_code(shown.lower()) == code
    assert community.normalize_recovery_code("  " + shown.replace("-", " ") + "  ") == code
    assert community.normalize_recovery_code("O0I1L1") == "001111"
    assert community.normalize_recovery_code(None) == ""


async def test_register_returns_recovery_code_once(store):
    async with await _client(store) as client:
        body = await _register(client)
        code = body["recovery_code"]
        assert code and code != body["token"]
        assert len(community.normalize_recovery_code(code)) == community.RECOVERY_LEN
        me = await (await client.get("/api/community/me", headers=_auth(body["token"]))).json()
        assert "recovery_code" not in me


async def test_recover_rotates_token_and_code(store):
    async with await _client(store) as client:
        reg = await _register(client, "عمر")
        old_token, old_code = reg["token"], reg["recovery_code"]

        resp = await client.post(
            "/api/community/recover", json={"code": old_code}, headers=ORIGIN
        )
        assert resp.status == 200, await resp.text()
        body = await resp.json()
        new_token, new_code = body["token"], body["recovery_code"]
        assert body["user"]["name"] == "عمر"
        assert new_token != old_token and new_code != old_code

        # التوكن القديم بطل خلاص
        assert (await client.get("/api/community/me", headers=_auth(old_token))).status == 401
        assert (await client.get("/api/community/me", headers=_auth(new_token))).status == 200

        # الكود القديم استخدام واحد: بطل
        resp = await client.post("/api/community/recover", json={"code": old_code}, headers=ORIGIN)
        assert resp.status == 404
        # والكود الجديد شغال
        resp = await client.post("/api/community/recover", json={"code": new_code}, headers=ORIGIN)
        assert resp.status == 200


async def test_recover_rejects_bad_and_unknown_codes(store):
    async with await _client(store) as client:
        await _register(client)
        resp = await client.post("/api/community/recover", json={"code": "SHORT"}, headers=ORIGIN)
        assert resp.status == 400
        assert (await resp.json())["error"] == "invalid_code"

        resp = await client.post("/api/community/recover", json={}, headers=ORIGIN)
        assert resp.status == 400

        resp = await client.post(
            "/api/community/recover", json={"code": "ZZZZZZZZZZ"}, headers=ORIGIN
        )
        assert resp.status == 404
        assert (await resp.json())["error"] == "not_found"


async def test_recover_rate_limited_per_ip(store):
    async with await _client(store) as client:
        await _register(client)
        codes = []
        for _ in range(community.RECOVER_LIMIT[0] + 1):
            resp = await client.post(
                "/api/community/recover", json={"code": "ZZZZZZZZZZ"}, headers=ORIGIN
            )
            codes.append(resp.status)
        assert codes[0] == 404
        assert codes[-1] == 429
        assert codes.count(429) == 1


async def test_recovery_code_button_rotates(store):
    async with await _client(store) as client:
        reg = await _register(client)
        token, first = reg["token"], reg["recovery_code"]

        resp = await client.post("/api/community/recovery-code", headers=ORIGIN)
        assert resp.status == 401

        resp = await client.post("/api/community/recovery-code", headers=_auth(token))
        assert resp.status == 200
        second = (await resp.json())["recovery_code"]
        assert second != first

        # القديم بطل، والجديد شغال
        assert (
            await client.post("/api/community/recover", json={"code": first}, headers=ORIGIN)
        ).status == 404
        assert (
            await client.post("/api/community/recover", json={"code": second}, headers=ORIGIN)
        ).status == 200


async def test_existing_database_migrates_and_keeps_working(tmp_path, monkeypatch):
    """قاعدة من الشكل القديم بالظبط (نفس ما كان منشورًا قبل الميزة) — زي اللي على /data.

    الشكل القديم = نفس SCHEMA الحالي من غير عمود recovery_hash، وده اللي كان
    بيتبني في اللايف. الترقية لازم تضيف العمود وتسبّب البيانات والتوكنات كما هي.
    """
    legacy_schema = community.SCHEMA.replace(
        ",\n    recovery_hash TEXT NOT NULL DEFAULT ''", ""
    )
    assert "recovery_hash" not in legacy_schema

    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(legacy_schema)
    token = "legacy-token-from-before-the-feature"
    stamp = "2026-12-01T10:00:00+02:00"
    conn.execute(
        "INSERT INTO users (id, token_hash, name, avatar_v, created_at, last_seen)"
        " VALUES (1, ?, ?, 0, ?, ?)",
        (community.hash_token(token), "عمر", stamp, stamp),
    )
    conn.execute(
        "INSERT INTO posts (board, user_id, text, created_at) VALUES ('quran', 1, ?, ?)",
        ("منشور قديم", stamp),
    )
    conn.execute(
        "INSERT INTO messages (room, user_id, text, created_at) VALUES ('general', 1, ?, ?)",
        ("رسالة قديمة", stamp),
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("COMMUNITY_DB_PATH", str(path))
    store = community.CommunityStore(str(path))
    async with await _client(store) as client:
        # التوكن القديم لسه شغال بعد الترقية
        resp = await client.get("/api/community/me", headers=_auth(token))
        assert resp.status == 200, await resp.text()
        assert (await resp.json())["user"]["name"] == "عمر"

        # والبيانات القديمة زي ما هي
        posts = await (
            await client.get("/api/community/boards/quran/posts", headers=ORIGIN)
        ).json()
        assert [p["text"] for p in posts["posts"]] == ["منشور قديم"]
        room = await (
            await client.get("/api/community/rooms/general/messages", headers=ORIGIN)
        ).json()
        assert [m["text"] for m in room["messages"]] == ["رسالة قديمة"]

        # ويقدر ياخد كود استرجاع بالزرار ويسترجع بيه
        resp = await client.post("/api/community/recovery-code", headers=_auth(token))
        assert resp.status == 200
        code = (await resp.json())["recovery_code"]

        resp = await client.post("/api/community/recover", json={"code": code}, headers=ORIGIN)
        assert resp.status == 200
        fresh = (await resp.json())["token"]
        assert (await client.get("/api/community/me", headers=_auth(fresh))).status == 200
        assert (await client.get("/api/community/me", headers=_auth(token))).status == 401

    # الترقية idempotent: فتح تاني على نفس القاعدة مش بيفشل ولا بيلمس حاجة
    again = community.CommunityStore(str(path))

    def check(c):
        return {row[1] for row in c.execute("PRAGMA table_info(users)")}

    assert "recovery_hash" in await again.run(check)
