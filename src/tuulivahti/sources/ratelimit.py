"""Persistent rate limiter shared by all processes on this machine.

Purpose: respect published source limits (Fingrid: one request every 2 s and 10 000 per 24 h per
key) across `vahti update`, backfills and spikes, even when they run in different processes or
after a restart. Every live call goes through `acquire()`.
Inputs: state-file path, minimum interval, daily limit, stop fraction (default 95 %, design D5).
Outputs: `acquire()` blocks until the next request is allowed and records it, or raises
`BudgetExhausted` once the last 24 hours hold `stop_fraction * daily_limit` requests. State is a
JSON list of request times guarded by an exclusive file lock (`fcntl`, macOS/Linux).
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 2) and
design.md (D5).
"""

from __future__ import annotations

import fcntl
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

from tuulivahti.sources.base import BudgetExhausted

DAY_S = 86_400


class RateLimiter:
    """Interval limiter plus a rolling 24-hour request counter, persisted on disk."""

    def __init__(
        self,
        state_path: Path,
        *,
        min_interval_s: float,
        daily_limit: int,
        stop_fraction: float = 0.95,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.state_path = Path(state_path)
        self.min_interval_s = min_interval_s
        self.daily_limit = daily_limit
        self.stop_at = int(daily_limit * stop_fraction)
        self._clock = clock
        self._sleep = sleep

    @property
    def _lock_path(self) -> Path:
        return self.state_path.with_name(self.state_path.name + ".lock")

    def _read(self, now: float) -> list[float]:
        try:
            stamps = json.loads(self.state_path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return []
        return [t for t in stamps if now - t < DAY_S]

    def _write(self, stamps: list[float]) -> None:
        tmp = self.state_path.with_name(self.state_path.name + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(stamps))
        os.replace(tmp, self.state_path)

    def used_last_24h(self) -> int:
        return len(self._read(self._clock()))

    def remaining(self) -> int:
        """Requests left before the stop threshold."""
        return max(0, self.stop_at - self.used_last_24h())

    def acquire(self) -> None:
        """Wait for the next free slot and record the request; raise when the budget is spent."""
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            now = self._clock()
            stamps = self._read(now)
            if len(stamps) >= self.stop_at:
                raise BudgetExhausted(
                    f"{len(stamps)} requests in the last 24 h; stopping at {self.stop_at} "
                    f"({int(100 * self.stop_at / self.daily_limit)} % of {self.daily_limit})"
                )
            if stamps:
                wait = self.min_interval_s - (now - stamps[-1])
                if wait > 0:
                    self._sleep(wait)
            stamps.append(self._clock())
            self._write(stamps)
