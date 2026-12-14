#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""V2 spike: snapshot Fingrid 245 (rolling wind forecast) and 246 (day-ahead) as issued.

Purpose: record what Fingrid's forecasts said at each moment, so V2 can compare
them with the history the API serves later (is 245 overwritten? is 246 revised?).
Inputs: FINGRID_API_KEY (env or `.env`). One run = one snapshot of 245 for the
next 72 h (2 requests or more if paginated), plus 246 once per Helsinki day after 12:30.
Outputs: `spikes/output/v2_245_<fetch-time-utc>.json` and
`spikes/output/v2_246_<fetch-time-utc>.json`; each holds the raw pages, the request
parameters and `fetched_at_utc`. Existing files are never modified.
Reference: docs/verification.md#v2-does-fingrid-245-overwrite-history-is-246-ever-revised,
openspec/changes/m0-markets-core/design.md (D4 issued-at semantics).

Run once:      uv run spikes/v2_fingrid_snapshots.py
Run every 15 minutes (cron, always-on machine; macOS: a LaunchAgent with StartInterval 900):
  */15 * * * * cd /path/to/tuulivahti && /path/to/uv run spikes/v2_fingrid_snapshots.py \
    >> spikes/output/v2.log 2>&1
The scheduler host's clock must be correct (NTP); the fetch time in the file name is the
`issued_at_utc` of the snapshot.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import _fingrid as fg

HELSINKI = ZoneInfo("Europe/Helsinki")
HORIZON = timedelta(hours=72)
DAY_AHEAD_AFTER = (12, 30)  # Helsinki local time at which 246 for tomorrow is fetched
MAX_PAGES = 20  # safety stop for pagination loops


def iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_pages(dataset: int, start: datetime, end: datetime) -> list[dict]:
    """Fetch all pages (V1: page 1 carries `lastPage`; later pages do not carry `nextPage`)."""
    params: dict = {
        "startTime": iso(start),
        "endTime": iso(end),
        "format": "json",
        "pageSize": 20000,
    }
    r = fg.get(f"/datasets/{dataset}/data", params)
    r.raise_for_status()
    pages = [r.json()]
    last_page = int(pages[0].get("pagination", {}).get("lastPage") or 1)
    if last_page > MAX_PAGES:
        raise RuntimeError(f"dataset {dataset}: {last_page} pages, more than {MAX_PAGES}")
    for page in range(2, last_page + 1):
        r = fg.get(f"/datasets/{dataset}/data", {**params, "page": page})
        r.raise_for_status()
        pages.append(r.json())
    return pages


def save(dataset: int, fetched: datetime, start: datetime, end: datetime, pages: list[dict]) -> str:
    fg.OUTPUT.mkdir(parents=True, exist_ok=True)
    name = f"v2_{dataset}_{fetched.strftime('%Y%m%dT%H%M%SZ')}.json"
    path = fg.OUTPUT / name
    envelope = {
        "dataset": dataset,
        "fetched_at_utc": iso(fetched),
        "request_start_utc": iso(start),
        "request_end_utc": iso(end),
        "pages": pages,
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(envelope))
    tmp.rename(path)  # atomic: a half-written file never looks like a snapshot
    return name


def snapshot_245(now: datetime) -> str:
    start = now.replace(minute=now.minute - now.minute % 15, second=0, microsecond=0)
    end = start + HORIZON
    pages = fetch_pages(245, start, end)
    return save(245, datetime.now(UTC), start, end, pages)


def day_ahead_due(now: datetime) -> bool:
    """True once per Helsinki day, after 12:30 local, when today's 246 file is missing."""
    local = now.astimezone(HELSINKI)
    if (local.hour, local.minute) < DAY_AHEAD_AFTER:
        return False
    marker = fg.OUTPUT / f"v2_246_done_{local.date().isoformat()}"
    return not marker.exists()


def snapshot_246(now: datetime) -> str:
    local = now.astimezone(HELSINKI)
    tomorrow = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    start, end = tomorrow, tomorrow + timedelta(days=1)  # whole next Helsinki day
    pages = fetch_pages(246, start, end)
    name = save(246, datetime.now(UTC), start, end, pages)
    (fg.OUTPUT / f"v2_246_done_{local.date().isoformat()}").touch()
    return name


def main() -> int:
    now = datetime.now(UTC)
    status = 0
    try:
        print(f"{iso(now)} wrote {snapshot_245(now)}")
    except fg.BudgetExhausted as e:
        print(f"{iso(now)} STOP budget: {e}")
        return 2
    except Exception as e:  # keep going so 246 is not lost because 245 failed
        print(f"{iso(now)} ERROR 245: {type(e).__name__}: {e}", file=sys.stderr)
        status = 1
    if day_ahead_due(now):
        try:
            print(f"{iso(now)} wrote {snapshot_246(now)}")
        except Exception as e:
            print(f"{iso(now)} ERROR 246: {type(e).__name__}: {e}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
