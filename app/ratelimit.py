"""Small in-memory sliding-window rate limiter.

Per process: with several app instances each enforces its own window, so the
effective limit is N x the setting. Good enough to stop bursts and scripts;
move to Redis if you run many instances.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request


class RateLimiter:
    def __init__(self, limit: int, window_s: float = 60.0) -> None:
        self.limit = limit
        self.window_s = window_s
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> float | None:
        """Record a hit. Returns None if allowed, else seconds until the next slot."""
        if self.limit <= 0:
            return None
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] >= self.window_s:
                hits.popleft()
            if len(hits) >= self.limit:
                return max(0.0, self.window_s - (now - hits[0]))
            hits.append(now)
            if len(self._hits) > 50_000:  # keep memory bounded
                for k in [k for k, v in self._hits.items() if not v][:10_000]:
                    del self._hits[k]
            return None


def client_ip(request: Request) -> str:
    # uvicorn --proxy-headers already resolves X-Forwarded-For into request.client
    return request.client.host if request.client else "unknown"


def enforce(limiter: RateLimiter, key: str, what: str) -> None:
    retry = limiter.check(key)
    if retry is not None:
        raise HTTPException(
            status_code=429,
            detail=f"Too many {what}. Please wait {int(retry) + 1} seconds.",
            headers={"Retry-After": str(int(retry) + 1)},
        )
