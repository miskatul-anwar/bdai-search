"""Shared request guards: the admin token check and a per-client rate limit."""

from __future__ import annotations

import hmac
import math
import time
from collections import deque
from typing import Callable

from fastapi import Header, HTTPException, Request


def build_require_admin(admin_token: str) -> Callable[..., None]:
    """Dependency that accepts only `admin_token`; with no token configured it always answers 503."""

    def require_admin(
        authorization: str | None = Header(None),
        x_kg_admin_token: str | None = Header(None),
    ) -> None:
        if not admin_token:
            raise HTTPException(status_code=503, detail="Admin API is disabled: set KG_ADMIN_TOKEN in .env.")
        supplied = x_kg_admin_token or ""
        if not supplied and authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
        if not supplied or not hmac.compare_digest(supplied.encode(), admin_token.encode()):
            raise HTTPException(status_code=401, detail="Missing or invalid admin token.")

    return require_admin


class RateLimiter:
    """Dependency allowing `limit` requests per client IP per `window` seconds (0 = unlimited).

    Counts live in this process, so each uvicorn worker keeps its own. The IP is the one uvicorn
    reports: behind a reverse proxy it is the real client only if the proxy sends X-Forwarded-For
    and uvicorn trusts it (`--forwarded-allow-ips`, default 127.0.0.1).
    """

    MAX_CLIENTS = 10_000

    def __init__(self, limit: int, window: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window = window
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}

    async def __call__(self, request: Request) -> None:
        # Async with no await: runs on the event loop, so no lock is needed.
        if self.limit <= 0:
            return
        now = self._clock()
        cutoff = now - self.window
        if len(self._hits) >= self.MAX_CLIENTS:
            self._hits = {k: h for k, h in self._hits.items() if h[-1] > cutoff}
        hits = self._hits.setdefault(request.client.host if request.client else "", deque())
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= self.limit:
            retry_after = max(1, math.ceil(hits[0] + self.window - now))
            raise HTTPException(
                status_code=429,
                detail=f"Too many AI requests. Try again in {retry_after} s.",
                headers={"Retry-After": str(retry_after)},
            )
        hits.append(now)
