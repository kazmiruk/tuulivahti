"""Shared Fingrid helper for verification spikes (V1, V2).

Purpose: one place for the x-api-key header, a rate limiter that is shared by
every spike process on this machine, and retries with backoff.
Inputs: FINGRID_API_KEY from the environment or the repository's `.env`.
Outputs: parsed JSON responses; request counter in `spikes/output/`.
Reference: docs/verification.md (V1, V2) and docs/sources.md (Fingrid limits:
1 request per 2 s, 10 000 per 24 h per key). Spike code only; M0 task 3.1
replaces this with the real client.
"""

from __future__ import annotations

import fcntl
import json
import os
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "spikes" / "output"
API_BASE = "https://data.fingrid.fi/api"

MIN_INTERVAL_S = 2.0  # published limit: one request every two seconds
DAILY_LIMIT = 10_000  # published limit per 24 h
DAILY_STOP = int(DAILY_LIMIT * 0.95)  # stop at 95 % of the budget (design D5)
MAX_ATTEMPTS = 5

_STATE = OUTPUT / "fingrid_ratelimit.json"
_LOCK = OUTPUT / "fingrid_ratelimit.lock"


class BudgetExhausted(RuntimeError):
    """Raised when the persisted 24 h request counter reaches 95 % of the limit."""


def load_api_key() -> str:
    """Read the key from the environment, falling back to `.env`. Never printed."""
    key = os.environ.get("FINGRID_API_KEY", "").strip()
    env_file = ROOT / ".env"
    if not key and env_file.exists():
        for line in env_file.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "FINGRID_API_KEY":
                key = value.strip().strip("'\"")
    if not key:
        raise SystemExit("FINGRID_API_KEY is empty: set it in .env (see .env.example).")
    return key


def _wait_for_slot() -> None:
    """Block until a request is allowed; record it. Safe across processes (flock)."""
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with open(_LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = time.time()
        stamps: list[float] = []
        if _STATE.exists():
            stamps = [t for t in json.loads(_STATE.read_text()) if now - t < 86_400]
        if len(stamps) >= DAILY_STOP:
            raise BudgetExhausted(f"{len(stamps)} requests in the last 24 h (stop at {DAILY_STOP})")
        if stamps:
            wait = MIN_INTERVAL_S - (now - stamps[-1])
            if wait > 0:
                time.sleep(wait)
        stamps.append(time.time())
        _STATE.write_text(json.dumps(stamps))


def requests_last_24h() -> int:
    """Number of requests recorded in the last 24 h by any spike on this machine."""
    if not _STATE.exists():
        return 0
    now = time.time()
    return sum(1 for t in json.loads(_STATE.read_text()) if now - t < 86_400)


def get(path: str, params: dict | None = None) -> httpx.Response:
    """GET `API_BASE + path` through the rate limiter; retry 429/5xx up to 5 times."""
    headers = {"x-api-key": load_api_key(), "Accept": "application/json"}
    delay = 2.0
    last: httpx.Response | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        _wait_for_slot()
        try:
            last = httpx.get(API_BASE + path, params=params, headers=headers, timeout=60)
        except httpx.TransportError:
            last = None
        if last is not None and last.status_code != 429 and last.status_code < 500:
            return last
        if attempt < MAX_ATTEMPTS:
            time.sleep(delay)
            delay *= 2
    if last is None:
        raise RuntimeError(f"{path}: transport errors on all {MAX_ATTEMPTS} attempts")
    return last
