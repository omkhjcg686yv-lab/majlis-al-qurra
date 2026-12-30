"""نفق عام مؤقت للخدمة حين لا يمنح المستضيف دومينًا عامًا.

cloudflared أولًا (نفق سريع بلا حساب)، وإن لم يعمل نجرب localhost.run عبر ssh.
الرابط عشوائي ويتغيّر إن أُعيد تشغيل العملية أو مات النفق، ولهذا يُبلَّغ عنه
للمالك عند كل إقلاع بدلًا من تخزينه.
"""
from __future__ import annotations

import asyncio
import logging
import os
import platform
import re
import stat
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

BIN_PATH = Path(os.getenv("CLOUDFLARED_PATH") or "/tmp/cloudflared")
CLOUDFLARED_BASE = "https://github.com/cloudflare/cloudflared/releases/latest/download"
CLOUDFLARE_URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")
LOCALHOSTRUN_URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.(?:lhr\.life|localhost\.run)")

_ARCH = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "armv7l": "arm",
}

_process: asyncio.subprocess.Process | None = None
_public_url: str | None = None
_via: str = ""


def public_url() -> str | None:
    return _public_url


def is_alive() -> bool:
    return _process is not None and _process.returncode is None


async def _download_cloudflared() -> Path | None:
    if BIN_PATH.exists() and os.access(BIN_PATH, os.X_OK):
        return BIN_PATH
    arch = _ARCH.get(platform.machine().lower())
    if arch is None:
        logger.warning("cloudflared: unsupported architecture %s", platform.machine())
        return None
    url = f"{CLOUDFLARED_BASE}/cloudflared-linux-{arch}"
    try:
        async with httpx.AsyncClient(timeout=90.0, follow_redirects=True) as client:
            response = await client.get(url)
            response.raise_for_status()
            BIN_PATH.parent.mkdir(parents=True, exist_ok=True)
            BIN_PATH.write_bytes(response.content)
        BIN_PATH.chmod(BIN_PATH.stat().st_mode | stat.S_IEXEC)
        logger.info("cloudflared downloaded (%s bytes)", BIN_PATH.stat().st_size)
        return BIN_PATH
    except Exception as exc:  # noqa: BLE001
        logger.warning("cloudflared download failed: %s", exc)
        return None


async def _drain(stream: asyncio.StreamReader, found: asyncio.Future, pattern: re.Pattern) -> None:
    """يقرأ مخرجات النفق سطرًا سطرًا، ويسلّم أول رابط يظهر ثم يفرّغ الباقي."""
    try:
        while True:
            line = await stream.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace").strip()
            if not text:
                continue
            logger.info("tunnel: %s", text[:300])
            if not found.done():
                match = pattern.search(text)
                if match:
                    found.set_result(match.group(0))
    except Exception:  # noqa: BLE001
        pass
    finally:
        if not found.done():
            found.set_result(None)


async def _start(command: list[str], pattern: re.Pattern, timeout: float) -> str | None:
    global _process
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        logger.warning("tunnel: command not found: %s", command[0])
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("tunnel: could not start %s: %s", command[0], exc)
        return None
    _process = process
    loop = asyncio.get_running_loop()
    found: asyncio.Future = loop.create_future()
    asyncio.create_task(_drain(process.stdout, found, pattern), name="tunnel-stdout")
    asyncio.create_task(_drain(process.stderr, found, pattern), name="tunnel-stderr")
    try:
        return await asyncio.wait_for(found, timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning("tunnel: no public url within %ss", timeout)
        return None


async def start_cloudflared(port: int, timeout: float = 45.0) -> str | None:
    binary = await _download_cloudflared()
    if binary is None:
        return None
    url = await _start(
        [str(binary), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
        CLOUDFLARE_URL_RE,
        timeout,
    )
    return url


async def start_localhost_run(port: int, timeout: float = 45.0) -> str | None:
    url = await _start(
        [
            "ssh",
            "-o", "StrictHostKeyChecking=no",
            "-o", "ServerAliveInterval=30",
            "-R", f"80:127.0.0.1:{port}",
            "nokey@localhost.run",
        ],
        LOCALHOSTRUN_URL_RE,
        timeout,
    )
    return url


async def start_public_tunnel(port: int, timeout: float = 45.0) -> str | None:
    """يجرّب cloudflared ثم localhost.run، ويعيد أصل الرابط (بلا مسار)."""
    global _public_url, _via
    for starter, name in ((start_cloudflared, "cloudflared"), (start_localhost_run, "localhostrun")):
        try:
            url = await starter(port, timeout)
        except Exception:  # noqa: BLE001
            logger.exception("tunnel: %s failed", name)
            url = None
        if url:
            _public_url = url.rstrip("/")
            _via = name
            logger.info("public tunnel ready via %s: %s", name, _public_url)
            return _public_url
        logger.warning("tunnel: %s gave no url", name)
    return None


async def is_reachable(url: str, timeout: float = 8.0) -> bool:
    """هل الخدمة العامة ترد فعلًا على /health؟ النفق قد يُعلن رابطًا قبل أن يعمل."""
    if not url:
        return False
    base = url.rstrip("/")
    if base.endswith("/api/exam-result"):
        base = base[: -len("/api/exam-result")]
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.get(f"{base}/health")
    except Exception:  # noqa: BLE001
        return False
    if getattr(response, "status_code", 0) != 200:
        return False
    try:
        return response.json().get("ok") is True
    except Exception:  # noqa: BLE001
        return False


async def wait_reachable(url: str, timeout: float = 90.0, interval: float = 5.0) -> bool:
    """ينتظر حتى يصبح الرابط شغالًا فعلًا، فلا يُعلَن رابط ميت."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        if await is_reachable(url):
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(interval)


def via() -> str:
    return _via


async def stop_tunnel() -> None:
    global _process
    if _process is not None and _process.returncode is None:
        try:
            _process.terminate()
            await asyncio.wait_for(_process.wait(), timeout=5)
        except Exception:  # noqa: BLE001
            pass
    _process = None
