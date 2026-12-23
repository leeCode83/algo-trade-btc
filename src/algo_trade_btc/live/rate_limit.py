"""Sliding-window REST rate limiter for Lighter API calls (todo 7.1).

Lighter Standard accounts allow 60 REST requests/minute; the engine targets <= 45
to leave headroom. The limiter is clock-injected so tests run offline.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Awaitable, Callable


class SlidingWindowRateLimiter:
    """Admits a call only while fewer than ``max_requests`` are inside the window."""

    def __init__(
        self,
        max_requests: int,
        window_seconds: float,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        if max_requests <= 0:
            raise ValueError(f"max_requests must be > 0, got {max_requests}")
        if window_seconds <= 0:
            raise ValueError(f"window_seconds must be > 0, got {window_seconds}")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._now = now_fn or time.monotonic
        self._events: deque[float] = deque()
        self.calls_made = 0

    def try_acquire(self) -> bool:
        """Record one call if the window still has budget; return whether it was admitted."""
        now = self._now()
        while self._events and now - self._events[0] >= self.window_seconds:
            self._events.popleft()
        if len(self._events) >= self.max_requests:
            return False
        self._events.append(now)
        self.calls_made += 1
        return True

    def seconds_until_slot(self) -> float:
        """Seconds until the oldest recorded call leaves the window (0 when a slot is free)."""
        if len(self._events) < self.max_requests:
            return 0.0
        return max(0.0, self.window_seconds - (self._now() - self._events[0]))

    def window_count(self) -> int:
        """Calls currently inside the window (prunes expired entries first)."""
        now = self._now()
        while self._events and now - self._events[0] >= self.window_seconds:
            self._events.popleft()
        return len(self._events)


async def wait_for_slot(
    limiter: SlidingWindowRateLimiter,
    sleep_fn: Callable[[float], Awaitable[None]],
) -> bool:
    """Sleep until the limiter admits a slot; return whether any sleeping happened."""
    waited = False
    while not limiter.try_acquire():
        waited = True
        await sleep_fn(limiter.seconds_until_slot())
    return waited
