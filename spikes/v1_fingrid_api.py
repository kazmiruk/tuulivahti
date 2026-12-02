#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""V1 spike: discover the Fingrid data endpoint, parameters, time format and pagination.

Purpose: answer V1 in docs/verification.md without guessing: what a response looks
like, which fields rows carry, how pagination works, how many requests a backfill needs.
Inputs: FINGRID_API_KEY (env or `.env`). Makes about 5 requests through the shared
rate limiter (1 per 2 s).
Outputs: a printed report and raw responses in `spikes/output/v1_*.json` (git-ignored).
Reference: docs/verification.md#v1-fingrid-api-details, docs/sources.md.

Run: uv run spikes/v1_fingrid_api.py
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import _fingrid as fg


def iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def shape(obj, depth: int = 0) -> str:
    """Compact description of a JSON structure (keys and types, one sample row)."""
    if isinstance(obj, dict):
        return "{" + ", ".join(f"{k}: {shape(v, depth + 1)}" for k, v in obj.items()) + "}"
    if isinstance(obj, list):
        return f"list[{len(obj)}] of " + (shape(obj[0], depth + 1) if obj else "?")
    return type(obj).__name__ + (f"={obj!r}" if depth > 0 else "")


def probe(label: str, dataset: int, start: datetime, end: datetime, **extra) -> dict | None:
    params = {"startTime": iso(start), "endTime": iso(end), "format": "json", **extra}
    r = fg.get(f"/datasets/{dataset}/data", params)
    print(f"\n== {label}: dataset {dataset}, params {params}")
    print(
        f"HTTP {r.status_code}, {len(r.content)} bytes, "
        f"content-type {r.headers.get('content-type')}"
    )
    interesting = {
        k: v
        for k, v in r.headers.items()
        if any(s in k.lower() for s in ("limit", "remaining", "retry", "rate", "quota"))
    }
    print("rate-limit related response headers:", interesting or "none")
    if r.status_code != 200:
        print("body (first 500 chars):", r.text[:500])
        return None
    body = r.json()
    fg.OUTPUT.mkdir(parents=True, exist_ok=True)
    (fg.OUTPUT / f"v1_{label}.json").write_text(json.dumps(body, indent=1))
    print("structure:", shape(body))
    return body


def main() -> None:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

    # 1. The request from verification.md: 3-minute wind actual over 6 hours.
    body = probe(
        "181_6h", 181, now - timedelta(hours=30), now - timedelta(hours=24), pageSize=20000
    )

    # 2. Pagination: ask for tiny pages and see which fields describe the next one.
    probe("181_page_size_5", 181, now - timedelta(hours=30), now - timedelta(hours=24), pageSize=5)
    probe(
        "181_page_2", 181, now - timedelta(hours=30), now - timedelta(hours=24), pageSize=5, page=2
    )

    # 3. Largest page size the server accepts (does it clamp or reject?).
    probe(
        "181_page_size_100000",
        181,
        now - timedelta(hours=30),
        now - timedelta(hours=24),
        pageSize=100000,
    )

    # 4. Rolling forecast 245: do rows carry a publication time? How far ahead do they reach?
    fc = probe("245_next_6h", 245, now, now + timedelta(hours=6), pageSize=20000)

    print("\n== Summary for docs/sources.md and the V1 row of docs/verification.md")
    if isinstance(body, dict):
        rows = body.get("data", [])
        print("rows in 6 h of dataset 181:", len(rows), "(3-min data: expect 120)")
        if rows:
            print("row fields:", sorted(rows[0]))
    if isinstance(fc, dict) and fc.get("data"):
        print("dataset 245 row fields:", sorted(fc["data"][0]))
        print("-> any field that looks like a publication/issue time decides V2 (check by eye)")
    print("requests recorded in the last 24 h:", fg.requests_last_24h(), "of", fg.DAILY_LIMIT)
    print(
        "Backfill estimate: 2024-01-01..2026-12 is ~1065 days = ~511 k rows of a 3-min series "
        "(480/day); at 20 000 rows per page that is ~26 requests per 3-min key."
    )


if __name__ == "__main__":
    main()
