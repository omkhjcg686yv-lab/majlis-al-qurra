"""المجالس الإضافية: ردود بتوكن، تفاعلات بتبديل، حضور، وقراءة عامة."""
from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer

from bot.web import community, community_extras

ORIGIN = {"Origin": community.PLATFORM_ORIGIN}
FOREIGN = {"Origin": "https://example.com"}
ADMIN = "secret-admin-token"


@pytest.fixture
def stores(tmp_path, monkeypatch):
    community_path = tmp_path / "community.db"
    extras_path = tmp_path / "community_extras.db"
    monkeypatch.setenv("COMMUNITY_DB_PATH", str(community_path))
    monkeypatch.setenv("COMMUNITY_EXTRAS_DB_PATH", str(extras_path))
    return (
        community.CommunityStore(str(community_path)),
        community_extras.ExtrasStore(str(extras_path)),
    )


async def _client(stores, with_extras: bool = True) -> TestClient:
    community_store, extras_store = stores
    app = community.build_community_app(store=community_store, admin_token=ADMIN)
    if with_extras:
        community_extras.add_community_extras_routes(
            app, store=extras_store, admin_token=ADMIN
        )
    return TestClient(TestServer(app))


def _auth(token: str) -> dict:
    return {**ORIGIN, "Authorization": f"Bearer {token}"}


async def _register(client, name: str = "عمر") -> str:
    resp = await client.post("/api/community/register", json={"name": name}, headers=ORIGIN)
    assert resp.status == 201, await resp.text()
    return (await resp.json())["token"]


async def _message(client, token: str, text: str = "السلام عليكم") -> int:
    resp = await client.post(
        "/api/community/rooms/general/messages", json={"text": text}, headers=_auth(token)
    )
    assert resp.status == 201, await resp.text()
    return (await resp.json())["message"]["id"]


# ── الفشل الآمن: من غير تسجيل الموديول ────────────────────────────────────

async def test_routes_are_404_when_module_not_registered(stores):
    async with await _client(stores, with_extras=False) as client:
        resp = await client.get("/api/community/rooms/general/replies", headers=ORIGIN)
        assert resp.status == 404
        resp = await client.get("/api/community/presence", headers=ORIGIN)
        assert resp.status == 404
        # الميزات القائمة زي ما هي
        resp = await client.get("/api/community/rooms", headers=ORIGIN)
        assert resp.status == 200


# ── الردود ────────────────────────────────────────────────────────────────

async def test_reply_needs_token_and_valid_message(stores):
    async with await _client(stores) as client:
        token = await _register(client)
        message_id = await _message(client, token)

        resp = await client.post(
            f"/api/community/messages/{message_id}/reply",
            json={"text": "وعليكم"},
            headers=ORIGIN,
        )
        assert resp.status == 401

        resp = await client.post(
            "/api/community/messages/9999/reply", json={"text": "وعليكم"}, headers=_auth(token)
        )
        assert resp.status == 404
        assert (await resp.json())["error"] == "not_found"

        resp = await client.post(
            f"/api/community/messages/{message_id}/reply",
            json={"text": "   "},
            headers=_auth(token),
        )
        assert resp.status == 400
        assert (await resp.json())["error"] == "empty"


async def test_reply_created_listed_and_idempotent(stores):
    async with await _client(stores) as client:
        token = await _register(client, "سارة")
        message_id = await _message(client, token)

        payload = {"text": "وعليكم السلام", "client_id": "abc-1"}
        resp = await client.post(
            f"/api/community/messages/{message_id}/reply", json=payload, headers=_auth(token)
        )
        assert resp.status == 201, await resp.text()
        reply = (await resp.json())["reply"]
        assert reply["message_id"] == message_id and reply["room"] == "general"
        assert reply["author"]["name"] == "سارة" and reply["mine"] is True
        assert reply["created_at"].startswith("20")

        resp = await client.post(
            f"/api/community/messages/{message_id}/reply", json=payload, headers=_auth(token)
        )
        assert resp.status == 200
        assert (await resp.json())["reply"]["id"] == reply["id"]

        resp = await client.get("/api/community/rooms/general/replies", headers=ORIGIN)
        assert resp.status == 200
        body = await resp.json()
        assert body["ok"] is True and len(body["replies"]) == 1
        assert body["cursor"] == reply["id"]
        assert body["replies"][0]["mine"] is False

        resp = await client.get(
            f"/api/community/rooms/general/replies?since={body['cursor']}", headers=ORIGIN
        )
        assert (await resp.json())["replies"] == []


# ── التفاعلات ─────────────────────────────────────────────────────────────

async def test_reaction_toggles_and_counts(stores):
    async with await _client(stores) as client:
        token = await _register(client)
        message_id = await _message(client, token)
        url = f"/api/community/messages/{message_id}/react"

        resp = await client.post(url, json={"emoji": "heart"}, headers=ORIGIN)
        assert resp.status == 401

        resp = await client.post(url, json={"emoji": "angry"}, headers=_auth(token))
        assert resp.status == 400
        assert (await resp.json())["error"] == "invalid_emoji"

        resp = await client.post(url, json={"emoji": "heart"}, headers=_auth(token))
        body = await resp.json()
        assert body["counts"] == {"heart": 1, "dua": 0, "star": 0}
        assert body["mine"] == ["heart"]

        resp = await client.post(url, json={"emoji": "heart"}, headers=_auth(token))
        body = await resp.json()
        assert body["counts"] == {"heart": 0, "dua": 0, "star": 0}
        assert body["mine"] == []

        resp = await client.post(url, json={"emoji": "dua"}, headers=_auth(token))
        body = await resp.json()
        assert body["counts"] == {"heart": 0, "dua": 1, "star": 0}
        assert body["mine"] == ["dua"]

        resp = await client.get("/api/community/rooms/general/reactions", headers=ORIGIN)
        body = await resp.json()
        assert body["ok"] is True
        assert body["changed"] == [message_id]
        assert {"message_id": message_id, "emoji": "dua", "count": 1} in body["reactions"]
        assert body["cursor"] > 0

        resp = await client.get(
            f"/api/community/rooms/general/reactions?since={body['cursor']}", headers=ORIGIN
        )
        assert (await resp.json())["changed"] == []


async def test_reaction_on_missing_message_is_404(stores):
    async with await _client(stores) as client:
        token = await _register(client)
        resp = await client.post(
            "/api/community/messages/424242/react", json={"emoji": "star"}, headers=_auth(token)
        )
        assert resp.status == 404


# ── الحضور ────────────────────────────────────────────────────────────────

async def test_presence_beat_and_count(stores):
    async with await _client(stores) as client:
        first = await _register(client, "عمر")
        second = await _register(client, "سارة")

        resp = await client.post(
            "/api/community/presence", json={"room": "general"}, headers=ORIGIN
        )
        assert resp.status == 401

        resp = await client.post(
            "/api/community/presence", json={"room": "general"}, headers=_auth(first)
        )
        assert (await resp.json())["count"] == 1

        resp = await client.post(
            "/api/community/presence", json={"room": "general"}, headers=_auth(second)
        )
        assert (await resp.json())["count"] == 2

        resp = await client.get("/api/community/presence?room=general", headers=ORIGIN)
        body = await resp.json()
        assert body["count"] == 2
        assert {user["name"] for user in body["users"]} == {"عمر", "سارة"}

        resp = await client.post(
            "/api/community/presence", json={"room": "nowhere"}, headers=_auth(first)
        )
        assert resp.status == 404


# ── CORS ──────────────────────────────────────────────────────────────────

async def test_cors_only_for_platform_origin(stores):
    async with await _client(stores) as client:
        resp = await client.get("/api/community/rooms/general/replies", headers=FOREIGN)
        assert resp.status == 200
        assert "Access-Control-Allow-Origin" not in resp.headers

        resp = await client.get("/api/community/rooms/general/replies", headers=ORIGIN)
        assert resp.headers["Access-Control-Allow-Origin"] == community.PLATFORM_ORIGIN

        resp = await client.options("/api/community/presence", headers=ORIGIN)
        assert resp.status == 204


# ── ختمة المنصة ───────────────────────────────────────────────────────────

async def test_khatma_take_conflict_and_release(stores):
    async with await _client(stores) as client:
        first = await _register(client, "عمر")
        second = await _register(client, "سارة")

        resp = await client.post("/api/community/khatma/take", json={"juz": 5}, headers=ORIGIN)
        assert resp.status == 401

        resp = await client.post(
            "/api/community/khatma/take", json={"juz": 31}, headers=_auth(first)
        )
        assert resp.status == 400
        assert (await resp.json())["error"] == "invalid_juz"

        resp = await client.post(
            "/api/community/khatma/take", json={"juz": 5}, headers=_auth(first)
        )
        assert resp.status == 200

        # جزء واحد لمستخدم واحد: التاني بياخد 409
        resp = await client.post(
            "/api/community/khatma/take", json={"juz": 5}, headers=_auth(second)
        )
        assert resp.status == 409
        assert (await resp.json())["error"] == "taken"

        # حجز واحد لكل مستخدم: الأول ياخد 6 فيسيب 5
        resp = await client.post(
            "/api/community/khatma/take", json={"juz": 6}, headers=_auth(first)
        )
        assert resp.status == 200
        state = await (await client.get("/api/community/khatma", headers=ORIGIN)).json()
        assert [item["juz"] for item in state["taken"]] == [6]
        assert state["total"] == 30 and state["done_count"] == 0
        assert state["taken"][0]["user"]["name"] == "عمر"
        assert state["month"].count("-") == 1

        # إعادة نفس الجزء لنفس المستخدم مش خطأ
        resp = await client.post(
            "/api/community/khatma/take", json={"juz": 6}, headers=_auth(first)
        )
        assert resp.status == 200

        # مش صاحبه مايعلّمهوش خلص
        resp = await client.post(
            "/api/community/khatma/done", json={"juz": 6}, headers=_auth(second)
        )
        assert resp.status == 404

        # مش صاحبه مايسيبوش
        resp = await client.post(
            "/api/community/khatma/release", json={"juz": 6}, headers=_auth(second)
        )
        assert resp.status == 404

        resp = await client.post(
            "/api/community/khatma/release", json={"juz": 6}, headers=_auth(first)
        )
        assert resp.status == 200
        state = await (await client.get("/api/community/khatma", headers=ORIGIN)).json()
        assert state["taken"] == []


async def test_khatma_done_and_certificate(stores):
    async with await _client(stores) as client:
        token = await _register(client, "عمر")
        await client.post("/api/community/khatma/take", json={"juz": 3}, headers=_auth(token))

        resp = await client.get("/api/community/khatma/certificate", headers=_auth(token))
        assert resp.status == 404

        resp = await client.post(
            "/api/community/khatma/done", json={"juz": 3}, headers=_auth(token)
        )
        assert resp.status == 200
        body = await resp.json()
        assert body["done"] is True and body["done_at"]

        resp = await client.get("/api/community/khatma/certificate", headers=_auth(token))
        assert resp.status == 200
        cert = await resp.json()
        assert cert["name"] == "عمر" and cert["juz"] == 3 and cert["done_count"] == 1
        assert cert["month"].count("-") == 1

        state = await (await client.get("/api/community/khatma", headers=ORIGIN)).json()
        assert state["done_count"] == 1
        assert state["taken"][0]["done"] is True


async def test_khatma_certificate_month_history(stores):
    async with await _client(stores) as client:
        reg = await (
            await client.post("/api/community/register", json={"name": "عمر"}, headers=ORIGIN)
        ).json()
        token, user_id = reg["token"], reg["user"]["id"]
        other = await _register(client, "سارة")

        past = "1448-06"  # شهر فات — مش الشهر الحالي

        def seed(conn):
            conn.execute(
                "INSERT INTO khatma (juz, month, user_id, taken_at, done, done_at)"
                " VALUES (?, ?, ?, ?, 1, ?)",
                (7, past, user_id, "2026-11-20T21:00:00+02:00", "2026-11-21T06:00:00+02:00"),
            )

        await stores[1].run(seed)

        # الشهر الحالي مفيهوش حاجة
        resp = await client.get("/api/community/khatma/certificate", headers=_auth(token))
        assert resp.status == 404

        # شهادة الشهر اللي فات متاحة
        resp = await client.get(
            f"/api/community/khatma/certificate?month={past}", headers=_auth(token)
        )
        assert resp.status == 200, await resp.text()
        cert = await resp.json()
        assert cert["month"] == past and cert["juz"] == 7 and cert["done_count"] == 1
        assert cert["done_at"] == "2026-11-21T06:00:00+02:00"
        assert cert["name"] == "عمر"

        # شهر مفيهوش حاجة
        resp = await client.get(
            "/api/community/khatma/certificate?month=1447-01", headers=_auth(token)
        )
        assert resp.status == 404

        # صيغة شهر غلط
        for bad in ("1448-13", "1448-1", "abc", "1448/06"):
            resp = await client.get(
                f"/api/community/khatma/certificate?month={bad}", headers=_auth(token)
            )
            assert resp.status == 400, bad
            assert (await resp.json())["error"] == "invalid_month"

        # حد تاني بيطلب نفس الشهر: ٤٠٤ مش ٤٠٣ — ما يعرفش إن حد تاني خلّص
        resp = await client.get(
            f"/api/community/khatma/certificate?month={past}", headers=_auth(other)
        )
        assert resp.status == 404

        # قايمة شهور المستخدم
        resp = await client.get("/api/community/khatma/months", headers=ORIGIN)
        assert resp.status == 401
        resp = await client.get("/api/community/khatma/months", headers=_auth(token))
        assert resp.status == 200
        assert (await resp.json())["months"] == [
            {
                "month": past,
                "done_count": 1,
                "last_juz": 7,
                "last_done_at": "2026-11-21T06:00:00+02:00",
            }
        ]
        resp = await client.get("/api/community/khatma/months", headers=_auth(other))
        assert (await resp.json())["months"] == []


async def test_admin_delete_user_removes_everything(stores):
    async with await _client(stores) as client:
        reg_v = await (
            await client.post("/api/community/register", json={"name": "ضحية"}, headers=ORIGIN)
        ).json()
        reg_o = await (
            await client.post("/api/community/register", json={"name": "آخر"}, headers=ORIGIN)
        ).json()
        v_tok, v_id = reg_v["token"], reg_v["user"]["id"]
        o_tok, o_id = reg_o["token"], reg_o["user"]["id"]

        v_msg = await _message(client, v_tok, "رسالة الضحية")
        o_msg = await _message(client, o_tok, "رسالة الآخر")

        # رد الضحية على رسالة الآخر، ورد الآخر على رسالة الضحية
        await client.post(
            f"/api/community/messages/{o_msg}/reply", json={"text": "رد الضحية"}, headers=_auth(v_tok)
        )
        await client.post(
            f"/api/community/messages/{v_msg}/reply", json={"text": "رد الآخر"}, headers=_auth(o_tok)
        )
        # تفاعل الضحية على رسالة الآخر، وتفاعل الآخر على رسالة الضحية
        await client.post(
            f"/api/community/messages/{o_msg}/react", json={"emoji": "heart"}, headers=_auth(v_tok)
        )
        await client.post(
            f"/api/community/messages/{v_msg}/react", json={"emoji": "dua"}, headers=_auth(o_tok)
        )
        # الضحية حاجز جزء في الختمة
        assert (
            await client.post("/api/community/khatma/take", json={"juz": 9}, headers=_auth(v_tok))
        ).status == 200

        # توكن مستخدم عادي مش إشراف
        resp = await client.post(
            f"/admin/community/users/{v_id}/delete", headers=_auth(o_tok)
        )
        assert resp.status == 401
        resp = await client.post(f"/admin/community/users/{v_id}/delete", headers=ORIGIN)
        assert resp.status == 401

        resp = await client.post(f"/admin/community/users/{v_id}/delete", headers=_auth(ADMIN))
        assert resp.status == 200, await resp.text()
        body = await resp.json()
        assert body["deleted"] is True and body["id"] == v_id
        assert body["messages"] == 1 and body["users_left"] == 1

        # رسايله وردوده وتفاعلاته وحجزه راحوا
        room = await (
            await client.get("/api/community/rooms/general/messages", headers=ORIGIN)
        ).json()
        assert [m["id"] for m in room["messages"]] == [o_msg]
        replies = await (
            await client.get("/api/community/rooms/general/replies?tail=1&limit=100", headers=ORIGIN)
        ).json()
        assert replies["replies"] == []
        reactions = await (
            await client.get("/api/community/rooms/general/reactions?tail=1&limit=100", headers=ORIGIN)
        ).json()
        assert reactions["changed"] == []
        state = await (await client.get("/api/community/khatma", headers=ORIGIN)).json()
        assert state["taken"] == []

        # توكنه بطل
        assert (await client.get("/api/community/me", headers=_auth(v_tok))).status == 401

        # تاني مرة: ٤٠٤ مش ٤٠٣
        resp = await client.post(f"/admin/community/users/{v_id}/delete", headers=_auth(ADMIN))
        assert resp.status == 404

        # والآخر زي ما هو
        assert (await client.get("/api/community/me", headers=_auth(o_tok))).status == 200


async def test_admin_stats_needs_secret_and_counts(stores):
    async with await _client(stores) as client:
        token = await _register(client, "عمر")
        await _message(client, token)
        await client.post("/api/community/khatma/take", json={"juz": 4}, headers=_auth(token))

        assert (await client.get("/admin/community/stats", headers=ORIGIN)).status == 401
        assert (await client.get("/admin/community/stats", headers=_auth(token))).status == 401

        resp = await client.get("/admin/community/stats", headers=_auth(ADMIN))
        assert resp.status == 200, await resp.text()
        body = await resp.json()
        assert body["ok"] is True
        assert body["users"] == 1 and body["messages"] == 1
        assert body["khatma_taken"] == 1 and body["khatma_done"] == 0
        assert body["month"].count("-") == 1
        assert "replies" in body and "posts" in body


async def test_replies_tail_and_before_paging(stores):
    async with await _client(stores) as client:
        token = await _register(client, "عمر")
        message_id = await _message(client, token)
        ids = []
        for i in range(3):
            resp = await client.post(
                f"/api/community/messages/{message_id}/reply",
                json={"text": f"رد {i}"},
                headers=_auth(token),
            )
            assert resp.status == 201, await resp.text()
            ids.append((await resp.json())["reply"]["id"])

        # tail=1: آخر ردّين، بترتيب تصاعدي (الأحدث في الآخر)
        body = await (
            await client.get("/api/community/rooms/general/replies?tail=1&limit=2", headers=ORIGIN)
        ).json()
        assert [r["id"] for r in body["replies"]] == ids[-2:]
        assert body["cursor"] == ids[-1]
        assert body["has_older"] is True and body["has_more"] is False

        # before: اللي قبل الـid ده — للسحب لورا
        body = await (
            await client.get(
                f"/api/community/rooms/general/replies?before={ids[1]}&limit=2", headers=ORIGIN
            )
        ).json()
        assert [r["id"] for r in body["replies"]] == [ids[0]]
        assert body["has_older"] is False and body["has_more"] is True

        # من غير tail: السلوك القديم بالحرف — من الأقدم
        body = await (
            await client.get("/api/community/rooms/general/replies?limit=2", headers=ORIGIN)
        ).json()
        assert [r["id"] for r in body["replies"]] == ids[:2]
        assert body["has_more"] is True


async def test_reactions_tail_returns_newest_window(stores):
    async with await _client(stores) as client:
        first = await _register(client, "عمر")
        second = await _register(client, "سارة")
        m1 = await _message(client, first, "أولى")
        m2 = await _message(client, second, "تانية")
        await client.post(
            f"/api/community/messages/{m1}/react", json={"emoji": "heart"}, headers=_auth(first)
        )
        await client.post(
            f"/api/community/messages/{m2}/react", json={"emoji": "star"}, headers=_auth(first)
        )

        body = await (
            await client.get(
                "/api/community/rooms/general/reactions?tail=1&limit=1", headers=ORIGIN
            )
        ).json()
        assert body["changed"] == [m2]
        assert body["has_older"] is True
        assert any(r["message_id"] == m2 and r["emoji"] == "star" for r in body["reactions"])


def test_hijri_month_matches_platform_calendar():
    from datetime import datetime

    assert community_extras.hijri_ymd(datetime(2027, 1, 2, 12, 0)) == (1448, 7, 24)
    assert community_extras.current_khatma_month(datetime(2027, 2, 8, 12, 0)) == "1448-09"


def test_hijri_table_known_dates():
    from datetime import datetime

    cases = {
        (2027, 1, 9): (1448, 8, 1),    # ١ شعبان
        (2027, 2, 7): (1448, 8, 30),   # ٣٠ شعبان — آخر يوم قبل رمضان
        (2027, 2, 8): (1448, 9, 1),    # ١ رمضان
        (2027, 3, 9): (1448, 10, 1),   # ١ شوال (رمضان ٢٩ يوم)
        (2018, 9, 11): (1440, 1, 1),   # أول يوم في الجدول
    }
    for gregorian, expected in cases.items():
        assert community_extras.hijri_ymd(datetime(*gregorian, 12, 0)) == expected


def test_khatma_month_flips_on_ramadan_first_day():
    from datetime import datetime

    # الشهر ٩ يبدأ ٨ فبراير ٢٠٢٧ بالظبط — مش ٧ فبراير
    assert community_extras.current_khatma_month(datetime(2027, 2, 7, 23, 59)) == "1448-08"
    assert community_extras.current_khatma_month(datetime(2027, 2, 8, 0, 1)) == "1448-09"
    # آخر يوم في الجدول
    assert community_extras.current_khatma_month(datetime(2043, 12, 2, 12, 0)) == "1465-12"


def test_hijri_out_of_range_returns_none_and_clamps():
    from datetime import datetime

    assert community_extras.hijri_ymd(datetime(2018, 9, 10, 12, 0)) is None
    assert community_extras.hijri_ymd(datetime(2043, 12, 3, 12, 0)) is None
    assert (
        community_extras.current_khatma_month(datetime(2043, 12, 3, 12, 0))
        == f"{community_extras.HIJRI_LAST_YEAR:04d}-12"
    )


# ── حذف الردود ────────────────────────────────────────────────────────────

async def test_reply_delete_permissions_and_visibility(stores):
    async with await _client(stores) as client:
        owner = await _register(client, "عمر")          # صاحب الرسالة الأصلية
        author = await _register(client, "سارة")        # صاحبة الرد
        stranger = await _register(client, "خالد")      # لا علاقة له
        message_id = await _message(client, owner)

        resp = await client.post(
            f"/api/community/messages/{message_id}/reply",
            json={"text": "رد"},
            headers=_auth(author),
        )
        reply_id = (await resp.json())["reply"]["id"]

        # بدون توكن / توكن غلط
        resp = await client.post(f"/api/community/replies/{reply_id}/delete", headers=ORIGIN)
        assert resp.status == 401
        resp = await client.post(
            f"/api/community/replies/{reply_id}/delete",
            headers={**ORIGIN, "Authorization": "Bearer nope"},
        )
        assert resp.status == 401

        # غريب: 403
        resp = await client.post(
            f"/api/community/replies/{reply_id}/delete", headers=_auth(stranger)
        )
        assert resp.status == 403
        assert (await resp.json())["error"] == "forbidden"

        # مش موجود: 404
        resp = await client.post("/api/community/replies/99999/delete", headers=_auth(owner))
        assert resp.status == 404

        # صاحب الرسالة الأصلية يقدر يحذف
        resp = await client.post(
            f"/api/community/replies/{reply_id}/delete", headers=_auth(owner)
        )
        assert resp.status == 200
        assert (await resp.json())["deleted"] is True

        # اختفى من القراءة فورًا
        body = await (
            await client.get("/api/community/rooms/general/replies", headers=ORIGIN)
        ).json()
        assert body["replies"] == []

        # حذف تاني: 404 (مش ظاهر أصلاً)
        resp = await client.post(
            f"/api/community/replies/{reply_id}/delete", headers=_auth(author)
        )
        assert resp.status == 404


async def test_reply_delete_by_author(stores):
    async with await _client(stores) as client:
        owner = await _register(client, "عمر")
        author = await _register(client, "سارة")
        message_id = await _message(client, owner)
        resp = await client.post(
            f"/api/community/messages/{message_id}/reply",
            json={"text": "رد"},
            headers=_auth(author),
        )
        reply_id = (await resp.json())["reply"]["id"]

        resp = await client.post(
            f"/api/community/replies/{reply_id}/delete", headers=_auth(author)
        )
        assert resp.status == 200
        body = await (
            await client.get("/api/community/rooms/general/replies", headers=ORIGIN)
        ).json()
        assert body["replies"] == []


# ── إشراف المالك: حذف رد بسرّ القراءة ─────────────────────────────────────

async def test_admin_delete_reply(stores):
    async with await _client(stores) as client:
        author = await _register(client, "سارة")
        owner = await _register(client, "عمر")
        message_id = await _message(client, owner)
        resp = await client.post(
            f"/api/community/messages/{message_id}/reply",
            json={"text": "رد"},
            headers=_auth(author),
        )
        reply_id = (await resp.json())["reply"]["id"]
        admin_url = f"/admin/community/replies/{reply_id}/delete"

        # بدون توكن / توكن مستخدم عادي / توكن غلط
        assert (await client.post(admin_url, headers=ORIGIN)).status == 401
        assert (await client.post(admin_url, headers=_auth(author))).status == 401
        assert (
            await client.post(
                admin_url, headers={**ORIGIN, "Authorization": "Bearer wrong-admin"}
            )
        ).status == 401

        # سرّ القراءة نفسه
        resp = await client.post(admin_url, headers=_auth(ADMIN))
        assert resp.status == 200
        assert (await resp.json())["deleted"] is True

        body = await (
            await client.get("/api/community/rooms/general/replies", headers=ORIGIN)
        ).json()
        assert body["replies"] == []

        # مش موجود بعد الحذف
        assert (await client.post(admin_url, headers=_auth(ADMIN))).status == 404

        # حذف المستخدمين بقى مسار إشراف بسرّ القراءة (قرار المالك) — بيتغطّى في
        # test_admin_delete_user_removes_everything، وهنا بس نتأكد إنه مقفول بغير السرّ
        assert (
            await client.post("/admin/community/users/1/delete", headers=ORIGIN)
        ).status == 401


# ── حذف الرسائل ───────────────────────────────────────────────────────────

async def test_message_delete_removes_message_replies_reactions(stores):
    async with await _client(stores) as client:
        owner = await _register(client, "عمر")
        other = await _register(client, "سارة")
        message_id = await _message(client, owner, "رسالة للاختبار")

        # رد وتفاعل عليها
        resp = await client.post(
            f"/api/community/messages/{message_id}/reply",
            json={"text": "رد"},
            headers=_auth(other),
        )
        assert resp.status == 201
        resp = await client.post(
            f"/api/community/messages/{message_id}/react",
            json={"emoji": "star"},
            headers=_auth(other),
        )
        assert resp.status == 200

        url = f"/api/community/messages/{message_id}/delete"

        # بدون توكن / مش صاحبها / مش موجودة
        assert (await client.post(url, headers=ORIGIN)).status == 401
        resp = await client.post(url, headers=_auth(other))
        assert resp.status == 403
        assert (await resp.json())["error"] == "forbidden"
        assert (
            await client.post("/api/community/messages/99999/delete", headers=_auth(owner))
        ).status == 404

        # صاحبها: الحذف
        resp = await client.post(url, headers=_auth(owner))
        assert resp.status == 200
        assert (await resp.json())["deleted"] is True

        # الرسالة اختفت
        body = await (
            await client.get("/api/community/rooms/general/messages", headers=ORIGIN)
        ).json()
        assert all(m["id"] != message_id for m in body["messages"])

        # الردود والتفاعلات اختفت معاها
        replies = await (
            await client.get("/api/community/rooms/general/replies", headers=ORIGIN)
        ).json()
        assert replies["replies"] == []
        reactions = await (
            await client.get("/api/community/rooms/general/reactions", headers=ORIGIN)
        ).json()
        assert all(item["message_id"] != message_id for item in reactions["reactions"])

        # حذف تاني: 404
        assert (await client.post(url, headers=_auth(owner))).status == 404
