"""Shared Fingrid helper for verification spikes (V1, V2).

Purpose: one place for the x-api-key header, a rate limiter that is shared by
every spike process on this machine, and retries with backoff.
Inputs: FINGRID_API_KEY from the environment or the repository's `.env`.
Outputs: parsed JSON responses; the request counter lives in `<data dir>/state/`.
Reference: docs/verification.md (V1, V2) and docs/sources.md (Fingrid limits:
1 request per 2 s, 10 000 per 24 h per key). Spike code only; M0 task 3.1
replaces this with the real client.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "spikes" / "output"
API_BASE = "https://data.fingrid.fi/api"

MAX_ATTEMPTS = 5

# The rate limiter is shared with `vahti update`/`backfill` (one counter, one lock per machine),
# so spikes and the collector together respect 1 request / 2 s and 95 % of 10 000 per 24 h.
from tuulivahti.config import resolve_paths  # noqa: E402
from tuulivahti.sources.base import BudgetExhausted  # noqa: E402,F401
from tuulivahti.sources.fingrid import fingrid_limiter  # noqa: E402

_LIMITER = fingrid_limiter(resolve_paths(ROOT).data_dir / "state")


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
    """Block until a request is allowed; record it (shared with the collector)."""
    _LIMITER.acquire()


def requests_last_24h() -> int:
    """Number of requests recorded in the last 24 h by any process on this machine."""
    return _LIMITER.used_last_24h()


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
