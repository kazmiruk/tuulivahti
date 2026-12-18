#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""V7 spike: ENTSO-E actual generation per unit (16.1.A / documentType A73) for Finland wind.

Purpose: see whether per-unit wind actuals exist for ≥100 MW units (validation of stages A/B).
Inputs: ENTSOE_TOKEN from `.env` (never written to output).
Outputs: `spikes/output/v7_entsoe_per_unit_wind.json` with unit codes and point counts.
Reference: docs/verification.md (V7), docs/sources.md (ENTSO-E).
"""

from __future__ import annotations

import json
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "spikes" / "output" / "v7_entsoe_per_unit_wind.json"
ENDPOINT = "https://web-api.tp.entsoe.eu/api"
FI = "10YFI-1--------U"
NS = {"ns": "urn:iec62325.351:tc57wg16:451-6:generationloaddocument:3:0"}
DELAY_S = 2.0
# One week in Nov 2025 (UTC period format yyyyMMddHHmm).
PERIOD_START = "202511010000"
PERIOD_END = "202511020000"  # weekly windows return HTTP 400; one UTC day fits rate limits
WIND_PSR_TYPES = frozenset({"B19", "A93", "B18"})


def read_token() -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("ENTSOE_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("ENTSOE_TOKEN is not set in .env")


def parse_units(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    if root.tag.endswith("Acknowledgement_MarketDocument"):
        reason = root.find(".//ns:Reason/ns:text", NS)
        raise ValueError(reason.text if reason is not None else "ENTSO-E acknowledgement (no data)")
    units: list[dict] = []
    for ts in root.findall(".//ns:TimeSeries", NS):
        psr = ts.find(".//ns:MktPSRType/ns:psrType", NS)
        psr_type = psr.text if psr is not None else None
        reg = ts.find("ns:registeredResource.mRID", NS)
        name = ts.find(".//ns:PowerSystemResources/ns:name", NS)
        points = ts.findall(".//ns:Point", NS)
        units.append(
            {
                "registeredResource": reg.text if reg is not None else None,
                "name": name.text if name is not None else None,
                "psrType": psr_type,
                "points": len(points),
            }
        )
    return units


def fetch_day(token: str, period_start: str, period_end: str) -> list[dict]:
    params = {
        "securityToken": token,
        "documentType": "A73",
        "processType": "A16",
        "in_Domain": FI,
        "periodStart": period_start,
        "periodEnd": period_end,
    }
    r = httpx.get(ENDPOINT, params=params, timeout=120)
    time.sleep(DELAY_S)
    r.raise_for_status()
    return parse_units(r.text)


def main() -> None:
    token = read_token()
    day_windows = [
        ("202511010000", "202511020000"),
        ("202511150000", "202511160000"),
        ("202512010000", "202512020000"),
    ]
    units: list[dict] = []
    wind_days: list[str] = []
    for start, end in day_windows:
        day_units = fetch_day(token, start, end)
        units.extend(day_units)
        if any(u.get("psrType") in WIND_PSR_TYPES for u in day_units):
            wind_days.append(start[:8])
    wind = [u for u in units if u.get("psrType") in WIND_PSR_TYPES]
    result = {
        "documentType": "A73",
        "processType": "A16",
        "in_Domain": FI,
        "wind_psr_types": sorted(WIND_PSR_TYPES),
        "day_windows_utc": day_windows,
        "days_with_wind_series": wind_days,
        "time_series_count": len(units),
        "wind_time_series_count": len(wind),
        "units_sample": sorted(wind, key=lambda x: x.get("registeredResource") or "")[:20],
        "wind_unit_ids": sorted(
            {u["registeredResource"] for u in wind if u.get("registeredResource")}
        ),
        "wind_unit_names": sorted({u["name"] for u in wind if u.get("name")}),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=2))
    print(
        f"wind_series={len(wind)} distinct_units={len(result['wind_unit_ids'])} "
        f"total_series={len(units)}"
    )


if __name__ == "__main__":
    main()
