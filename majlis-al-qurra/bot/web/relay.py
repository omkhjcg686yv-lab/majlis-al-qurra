"""إعلان رابط الخدمة العام على مرحّل خارجي، حتى يُقرأ بلا وسيط بشري.

الإعلان ثانوي: فشله لا يوقف البوت ولا يمنع النفق، ويُعاد المحاولة بضع مرات.
لا يُعلَن هنا أي سرّ ولا بيانات طلاب: الرابط ووقته وطريقة النفق فقط.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone

import httpx

logger = logging.getLogger(__name__)

RELAY_URL = os.getenv("EXAM_RELAY_URL") or "https://ntfy.sh/om-majlis-q-9x7v4b2n6k1d8s3f"
ATTEMPTS = 3
TIMEOUT = 10.0


async def announce(url: str, via: str) -> bool:
    """ينشر {"url","at","via"} على المرحّل. يعيد نجاح المحاولة، ولا يرفع استثناء."""
    if not url:
        return False
    payload = json.dumps(
        {
            "url": url.rstrip("/"),
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "via": via,
        },
        ensure_ascii=False,
    )
    for attempt in range(1, ATTEMPTS + 1):
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                response = await client.post(
                    RELAY_URL,
                    content=payload.encode("utf-8"),
                    headers={"Content-Type": "text/plain; charset=utf-8"},
                )
            if response.status_code < 400:
                logger.info("public url announced (%s, attempt %s)", via, attempt)
                return True
            logger.warning("relay answered %s (attempt %s)", response.status_code, attempt)
        except Exception as exc:  # noqa: BLE001
            logger.warning("relay post failed (attempt %s): %s", attempt, exc)
        await asyncio.sleep(2 * attempt)
    return False
