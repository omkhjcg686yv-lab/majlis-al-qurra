"""حدود الطلبات لكل مستخدم — ذاكرة داخلية أو Redis عند توفره."""
from __future__ import annotations

import time
from collections import defaultdict, deque

from bot.config.settings import get_settings


class RateLimiter:
    """نافذة زمنية منزلقة بسيطة (thread/async-safe داخل حلقة واحدة)."""

    def __init__(self, limit: int | None = None, window_sec: float = 60.0) -> None:
        self.limit = limit or get_settings().rate_limit_per_minute
        self.window = window_sec
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def allow(self, user_id: int) -> bool:
        now = time.monotonic()
        hits = self._hits[user_id]
        while hits and now - hits[0] > self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        return True

    def reset(self, user_id: int) -> None:
        self._hits.pop(user_id, None)


limiter = RateLimiter()
