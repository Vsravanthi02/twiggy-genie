"""Process-wide protection for the free-tier Gemini quota (requests per minute, requests per day, input tokens per minute).

Every model request, including each retry, passes `acquire()` first, so concurrent users share one budget and nobody can use it up
unboundedly. Time is injectable (fake clocks in tests). LIMITATIONS, stated honestly: the counters live in this process only. They
reset when it restarts and are not shared between workers, and the daily counter uses the UTC date while the provider resets its own
daily quota on its own schedule, so this is a conservative local guard, not a guarantee about the provider's project-wide quota.
"""
import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from app.agent.errors import LlmQueueFull, ProviderRateLimited, QuotaExhausted


class LlmRateLimiter:
    def __init__(
        self,
        *,
        requests_per_minute: int,
        daily_budget: int,
        input_tokens_per_minute: int,
        max_wait_seconds: float = 20.0,
        max_waiters: int = 8,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.rpm, self.daily, self.tpm = requests_per_minute, daily_budget, input_tokens_per_minute
        self.max_wait, self.max_waiters = max_wait_seconds, max_waiters
        self._clock, self._wall, self._sleep = clock, wall_clock, sleep
        self._requests: deque[float] = deque()
        self._tokens: deque[tuple[float, int]] = deque()
        self._lock = asyncio.Lock()
        self._waiters = 0
        self._blocked_until = 0.0
        self._day = self._today()
        self._day_count = 0
        self._day_blocked = False
        self.stats = {"granted": 0, "waited": 0, "rejected": 0, "provider_429": 0}

    def _today(self) -> str:
        return datetime.fromtimestamp(self._wall(), timezone.utc).date().isoformat()

    def _roll_day(self) -> None:
        today = self._today()
        if today != self._day:
            self._day, self._day_count, self._day_blocked = today, 0, False

    def _prune(self, now: float) -> None:
        while self._requests and now - self._requests[0] >= 60:
            self._requests.popleft()
        while self._tokens and now - self._tokens[0][0] >= 60:
            self._tokens.popleft()

    def _wait_needed(self, now: float) -> float:
        wait = max(0.0, self._blocked_until - now)
        if len(self._requests) >= self.rpm:
            wait = max(wait, 60 - (now - self._requests[0]))
        if sum(t for _, t in self._tokens) >= self.tpm and self._tokens:
            wait = max(wait, 60 - (now - self._tokens[0][0]))
        return wait

    async def acquire(self) -> None:
        """Take one request slot or raise. Never sleeps longer than `max_wait_seconds` in total per call."""
        if self._waiters >= self.max_waiters:
            self.stats["rejected"] += 1
            raise LlmQueueFull()
        self._waiters += 1
        waited = 0.0
        try:
            while True:
                async with self._lock:
                    self._roll_day()
                    if self._day_blocked or self._day_count >= self.daily:
                        self.stats["rejected"] += 1
                        raise QuotaExhausted()
                    now = self._clock()
                    self._prune(now)
                    wait = self._wait_needed(now)
                    if wait <= 0:
                        self._requests.append(now)
                        self._day_count += 1
                        self.stats["granted"] += 1
                        return
                if waited + wait > self.max_wait:
                    self.stats["rejected"] += 1
                    raise ProviderRateLimited(retry_after=round(wait, 1))
                self.stats["waited"] += 1
                await self._sleep(wait)
                waited += wait
        finally:
            self._waiters -= 1

    def record_usage(self, prompt_tokens: int | None) -> None:
        """Count real input tokens (from the provider's usage metadata) against the per-minute token budget."""
        if prompt_tokens:
            self._tokens.append((self._clock(), int(prompt_tokens)))

    def note_provider_rate_limit(self, retry_after: float | None, daily: bool) -> None:
        """The provider itself said 429: honour its Retry-After (bounded), or stop for the day when it is the daily quota."""
        self.stats["provider_429"] += 1
        if daily:
            self._day_blocked = True
        else:
            self._blocked_until = max(self._blocked_until, self._clock() + min(max(retry_after or 15.0, 1.0), 120.0))

    def snapshot(self) -> dict:
        self._roll_day()
        now = self._clock()
        self._prune(now)
        return {
            "requests_last_minute": len(self._requests), "requests_per_minute": self.rpm,
            "requests_today": self._day_count, "daily_budget": self.daily,
            "input_tokens_last_minute": sum(t for _, t in self._tokens), "input_tokens_per_minute": self.tpm,
            **self.stats,
        }
