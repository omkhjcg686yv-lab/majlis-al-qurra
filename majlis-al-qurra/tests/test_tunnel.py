"""نفق الخدمة العامة: قراءة الرابط من مخرجات cloudflared وترتيب المحاولات."""
from __future__ import annotations

import asyncio

from bot.web import tunnel


def _reader(*chunks: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    for chunk in chunks:
        reader.feed_data(chunk)
    reader.feed_eof()
    return reader


async def test_cloudflared_url_is_read_from_output():
    stream = _reader(
        b"INF Requesting new quick Tunnel on trycloudflare.com...\n",
        b"INF |  https://brave-lamp-tree-abc.trycloudflare.com  |\n",
        b"INF Registered tunnel connection\n",
    )
    loop = asyncio.get_running_loop()
    found: asyncio.Future = loop.create_future()
    await tunnel._drain(stream, found, tunnel.CLOUDFLARE_URL_RE)
    assert found.result() == "https://brave-lamp-tree-abc.trycloudflare.com"


async def test_localhost_run_url_is_recognised():
    stream = _reader(
        b"** your connection id is 1234 **\n",
        b"abc123.lhr.life tunneled with tls termination, https://abc123.lhr.life\n",
    )
    loop = asyncio.get_running_loop()
    found: asyncio.Future = loop.create_future()
    await tunnel._drain(stream, found, tunnel.LOCALHOSTRUN_URL_RE)
    assert found.result() == "https://abc123.lhr.life"


async def test_falls_back_to_localhost_run_when_cloudflared_fails(monkeypatch):
    async def no_cloudflared(port, timeout=45.0):
        return None

    async def localhost_run(port, timeout=45.0):
        return "https://fallback.lhr.life"

    monkeypatch.setattr(tunnel, "start_cloudflared", no_cloudflared)
    monkeypatch.setattr(tunnel, "start_localhost_run", localhost_run)
    url = await tunnel.start_public_tunnel(8080, timeout=1)
    assert url == "https://fallback.lhr.life"
    assert tunnel.public_url() == "https://fallback.lhr.life"


async def test_no_url_when_both_fail(monkeypatch):
    async def nothing(port, timeout=45.0):
        return None

    monkeypatch.setattr(tunnel, "start_cloudflared", nothing)
    monkeypatch.setattr(tunnel, "start_localhost_run", nothing)
    assert await tunnel.start_public_tunnel(8080, timeout=1) is None


def test_architecture_mapping_covers_the_common_containers():
    assert tunnel._ARCH["x86_64"] == "amd64"
    assert tunnel._ARCH["aarch64"] == "arm64"
