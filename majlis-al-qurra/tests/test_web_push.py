"""إشعارات Web Push: الاشتراك، الحفظ، المفتاح العام، والإرسال المحمي."""
from __future__ import annotations

import json

from aiohttp.test_utils import TestClient, TestServer

from bot.web import push

ORIGIN = {"Origin": push.PLATFORM_ORIGIN}
FOREIGN = {"Origin": "https://example.com"}

GOOD = {
    "subscription": {
        "endpoint": "https://fcm.googleapis.com/fcm/send/abc123",
        "keys": {"p256dh": "B" * 87, "auth": "a" * 22},
    },
    "user_id": 42,
}


async def _client(tmp_path, monkeypatch, *, key: bool = True, token: str = "secret-token"):
    if key:
        monkeypatch.setenv("VAPID_PUBLIC_KEY", "pub-key")
        monkeypatch.setenv("VAPID_PRIVATE_KEY", "priv-key")
    else:
        monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
        monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    store = push.SubscriptionStore(tmp_path / "push.json")
    app = push.build_push_app(store=store, admin_token=token)
    return TestClient(TestServer(app)), store


async def test_subscribe_persists_and_dedupes(tmp_path, monkeypatch):
    client, store = await _client(tmp_path, monkeypatch)
    async with client:
        first = await client.post(push.SUBSCRIBE_PATH, json=GOOD, headers=ORIGIN)
        assert first.status == 200
        body = await first.json()
        assert body["ok"] is True and body["count"] == 1 and body["ready"] is True
        again = await client.post(push.SUBSCRIBE_PATH, json=GOOD, headers=ORIGIN)
        assert (await again.json())["count"] == 1

    on_disk = json.loads((tmp_path / "push.json").read_text(encoding="utf-8"))
    assert len(on_disk) == 1
    assert on_disk[0]["endpoint"] == GOOD["subscription"]["endpoint"]
    assert on_disk[0]["user_id"] == 42


async def test_bad_subscriptions_are_rejected(tmp_path, monkeypatch):
    client, _store = await _client(tmp_path, monkeypatch)
    async with client:
        for bad in (
            {},
            {"endpoint": "http://insecure", "keys": {"p256dh": "x" * 40, "auth": "y" * 10}},
            {"endpoint": "https://ok.example/1", "keys": {}},
            {"endpoint": "https://ok.example/1", "keys": {"p256dh": "short", "auth": "y" * 10}},
            "not a dict",
        ):
            resp = await client.post(push.SUBSCRIBE_PATH, json=bad, headers=ORIGIN)
            assert resp.status == 400, bad


async def test_unsubscribe_removes_only_that_endpoint(tmp_path, monkeypatch):
    client, _store = await _client(tmp_path, monkeypatch)
    async with client:
        await client.post(push.SUBSCRIBE_PATH, json=GOOD, headers=ORIGIN)
        other = {"subscription": {"endpoint": "https://ok.example/2", "keys": GOOD["subscription"]["keys"]}}
        await client.post(push.SUBSCRIBE_PATH, json=other, headers=ORIGIN)
        removed = await client.post(
            push.UNSUBSCRIBE_PATH, json={"endpoint": GOOD["subscription"]["endpoint"]}, headers=ORIGIN
        )
        body = await removed.json()
        assert body["removed"] is True and body["count"] == 1
        missing = await client.post(
            push.UNSUBSCRIBE_PATH, json={"endpoint": "https://ok.example/2"}, headers=ORIGIN
        )
        assert (await missing.json())["removed"] is True


async def test_public_key_is_public_but_private_never_leaves(tmp_path, monkeypatch):
    client, _store = await _client(tmp_path, monkeypatch)
    async with client:
        resp = await client.get(push.PUBLIC_KEY_PATH, headers=ORIGIN)
        body = await resp.json()
        assert body["publicKey"] == "pub-key"
        assert body["enabled"] is True
        text = json.dumps(body)
        assert "priv-key" not in text


async def test_cors_only_for_platform_origin(tmp_path, monkeypatch):
    client, _store = await _client(tmp_path, monkeypatch)
    async with client:
        allowed = await client.get(push.PUBLIC_KEY_PATH, headers=ORIGIN)
        assert allowed.headers["Access-Control-Allow-Origin"] == push.PLATFORM_ORIGIN
        foreign = await client.get(push.PUBLIC_KEY_PATH, headers=FOREIGN)
        assert "Access-Control-Allow-Origin" not in foreign.headers


async def test_test_endpoint_needs_token_and_a_subscription(tmp_path, monkeypatch):
    client, _store = await _client(tmp_path, monkeypatch)
    async with client:
        assert (await client.post(push.TEST_PATH)).status == 401
        no_subs = await client.post(
            push.TEST_PATH, headers={"Authorization": "Bearer secret-token"}
        )
        assert no_subs.status == 404
        assert (await no_subs.json())["error"] == "no_subscriptions"


async def test_test_endpoint_sends_to_oldest(tmp_path, monkeypatch):
    client, _store = await _client(tmp_path, monkeypatch)
    calls = []

    async def fake_send(subscription, payload):
        calls.append((subscription["endpoint"], payload["title"]))
        return True, ""

    monkeypatch.setattr(push, "send_one", fake_send)
    async with client:
        await client.post(push.SUBSCRIBE_PATH, json=GOOD, headers=ORIGIN)
        resp = await client.post(
            push.TEST_PATH, headers={"Authorization": "Bearer secret-token"}
        )
        assert resp.status == 200
        assert (await resp.json())["sent"] == 1
    assert calls and calls[0][0] == GOOD["subscription"]["endpoint"]


async def test_not_configured_is_reported_not_crashed(tmp_path, monkeypatch):
    client, _store = await _client(tmp_path, monkeypatch, key=False)
    async with client:
        await client.post(push.SUBSCRIBE_PATH, json=GOOD, headers=ORIGIN)
        key = await (await client.get(push.PUBLIC_KEY_PATH, headers=ORIGIN)).json()
        assert key["enabled"] is False
        resp = await client.post(push.TEST_PATH, headers={"Authorization": "Bearer secret-token"})
        assert resp.status == 503
        assert (await resp.json())["error"] == "not_configured"


async def test_push_routes_mounted_on_the_web_app():
    from bot.web import exam_results

    app = exam_results.build_app(None, owner_id=7001, token="t")
    paths = {(r.method, r.resource.canonical) for r in app.router.routes()}
    assert ("POST", push.SUBSCRIBE_PATH) in paths
    assert ("POST", push.UNSUBSCRIBE_PATH) in paths
    assert ("GET", push.PUBLIC_KEY_PATH) in paths
