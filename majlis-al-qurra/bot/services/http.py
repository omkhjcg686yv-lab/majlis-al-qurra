"""عميل HTTP غير متزامن مشترك مع إعادة المحاولة."""
from __future__ import annotations

import asyncio

import httpx

USER_AGENT = "MajlisAlQurraBot/1.0 (+https://t.me/MajlisAlQurraBot)"


class HttpError(Exception):
    pass


async def get_json(
    url: str,
    *,
    params: dict | None = None,
    timeout: float = 15.0,
    retries: int = 2,
) -> dict:
    last_exc: Exception | None = None
    async with httpx.AsyncClient(
        timeout=timeout,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        follow_redirects=True,
    ) as client:
        for attempt in range(retries + 1):
            try:
                resp = await client.get(url, params=params)
                if resp.status_code == 204 or not resp.content:
                    raise HttpError("لم يُرجع المصدر أي بيانات.")
                resp.raise_for_status()
                return resp.json()
            except HttpError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < retries:
                    await asyncio.sleep(0.6 * (attempt + 1))
    raise HttpError(f"فشل الاتصال بالمصدر: {last_exc}")
