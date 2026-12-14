#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""V6 spike: FMI sounding multipoint coverage for one week (stations and launch times).

Purpose: training set size for hub-height model (M4); station list (M1 §2.2).
Inputs: WFS `fmi::observations::weather::sounding::multipointcoverage`.
Outputs: `spikes/output/v6_soundings_probe.json` (stations and launch count).
Reference: docs/verification.md (V6).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

WFS = "https://opendata.fmi.fi/wfs"
OUTPUT = Path(__file__).resolve().parent / "output"
QUERY = {
    "service": "WFS",
    "version": "2.0.0",
    "request": "getFeature",
    "storedquery_id": "fmi::observations::weather::sounding::multipointcoverage",
    "starttime": "2026-11-01T00:00:00Z",
    "endtime": "2026-11-03T00:00:00Z",
}


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    xml = httpx.get(WFS, params=QUERY, timeout=120).text
    if "ExceptionReport" in xml:
        exc = re.search(r"<ExceptionText>([^<]+)</ExceptionText>", xml)
        raise SystemExit(exc.group(1) if exc else "FMI WFS exception")
    stations = sorted(set(re.findall(r"<gml:name[^>]*>([^<]+)</gml:name>", xml)))
    times = re.findall(r"<gml:timePosition>([^<]+)</gml:timePosition>", xml)
    # Pair each station block roughly by order of appearance (one launch → many levels).
    launches = max(1, len(times) // max(len(stations), 1)) if stations else 0
    result = {
        "window": {"start": QUERY["starttime"], "end": QUERY["endtime"]},
        "stations": stations,
        "station_count": len(stations),
        "time_position_count": len(times),
        "approx_launches_per_station_week": launches,
        "xml_bytes": len(xml.encode()),
    }
    (OUTPUT / "v6_soundings_probe.json").write_text(json.dumps(result, indent=2))
    print(f"stations={len(stations)} time_positions={len(times)}")


if __name__ == "__main__":
    main()
