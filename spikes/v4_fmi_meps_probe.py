#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""V4 spike: FMI MEPS (Harmonie surface grid) in open WFS over a short window.

Purpose: run frequency, horizon, retention hints, surface-only parameters (M1 §2.3).
Inputs: FMI WFS stored query `fmi::forecast::harmonie::surface::grid` (no GPL fmiopendata).
Outputs: `spikes/output/v4_meps_probe.json` with time positions and GRIB reference count.
Reference: docs/verification.md (V4).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

WFS = "https://opendata.fmi.fi/wfs"
OUTPUT = Path(__file__).resolve().parent / "output"
STORED_QUERY = "fmi::forecast::harmonie::surface::grid"
DAY_WINDOWS = [
    ("2026-12-12T00:00:00Z", "2026-12-13T00:00:00Z"),
    ("2026-12-13T00:00:00Z", "2026-12-14T00:00:00Z"),
    ("2026-12-14T00:00:00Z", "2026-12-15T00:00:00Z"),
]


def probe_window(start: str, end: str) -> dict:
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "getFeature",
        "storedquery_id": STORED_QUERY,
        "starttime": start,
        "endtime": end,
    }
    xml = httpx.get(WFS, params=params, timeout=120).text
    times = sorted(set(re.findall(r"<gml:timePosition>([^<]+)</gml:timePosition>", xml)))
    return {
        "start": start,
        "end": end,
        "time_positions": times,
        "grib_file_references": len(re.findall(r"fileReference>", xml)),
        "xml_bytes": len(xml.encode()),
    }


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    days = [probe_window(s, e) for s, e in DAY_WINDOWS]
    all_times = sorted({t for d in days for t in d["time_positions"]})
    result = {
        "storedquery_id": STORED_QUERY,
        "days": days,
        "union_time_positions": all_times,
    }
    (OUTPUT / "v4_meps_probe.json").write_text(json.dumps(result, indent=2))
    print(f"days={len(days)} union_times={len(all_times)}")


if __name__ == "__main__":
    main()
