#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""V3 follow-up: ECMWF open-data on GCS for the last few calendar days (availability times).

Purpose: M1 task 0.1 — record per-run upload times on the configured mirror (docs/sources.md).
Inputs: public `https://storage.googleapis.com/ecmwf-open-data` (no key).
Outputs: `spikes/output/v3_ecmwf_gcs_recent.json`.
Reference: docs/verification.md (V3).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

BASE = "https://storage.googleapis.com/ecmwf-open-data"
OUTPUT = Path(__file__).resolve().parent / "output"
RUN_HOURS = (0, 6, 12, 18)
STEP_H = 3


def run_prefix(day: datetime, hour: int) -> str:
    ymd = day.strftime("%Y%m%d")
    return f"{ymd}/{hour:02d}z/ifs/0p25/oper/{ymd}{hour:02d}0000-{STEP_H}h-oper-fc.grib2"


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    today = datetime.now(UTC).date()
    days = [today - timedelta(days=i) for i in range(3)]
    results = []
    with httpx.Client() as client:
        for day in reversed(days):
            for hour in RUN_HOURS:
                path = run_prefix(datetime.combine(day, datetime.min.time(), tzinfo=UTC), hour)
                url = f"{BASE}/{path}"
                r = client.head(url, timeout=30)
                results.append(
                    {
                        "day": day.isoformat(),
                        "run_utc": f"{hour:02d}",
                        "status": r.status_code,
                        "last_modified": r.headers.get("Last-Modified"),
                        "content_length": r.headers.get("Content-Length"),
                    }
                )
    (OUTPUT / "v3_ecmwf_gcs_recent.json").write_text(json.dumps(results, indent=2))
    ok = sum(1 for x in results if x["status"] == 200)
    print(f"probes={len(results)} ok={ok}")


if __name__ == "__main__":
    main()
