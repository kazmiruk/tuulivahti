#!/usr/bin/env python3
"""Probe ENTSO-E wind generation forecasts (business type 14.1.D, document type A69).

Purpose: decide parameters for M0 task 4.2 before extending the entsoe plugin.
Inputs: ENTSOE_TOKEN from `.env` (never printed).
Outputs: spikes/output/v14_entsoe_wind_probe.json with HTTP status and parsed summary per try.
"""

from __future__ import annotations

import json
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "spikes" / "output" / "v14_entsoe_wind_probe.json"
ENDPOINT = "https://web-api.tp.entsoe.eu/api"
FI = "10YFI-1--------U"
NS = {"ns": "urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3"}
DELAY = 2.0

TRIES = [
    ("day_ahead_A01", {"documentType": "A69", "processType": "A01", "psrType": "B19"}),
    (
        "day_ahead_A01_out",
        {
            "documentType": "A69",
            "processType": "A01",
            "psrType": "B19",
            "out_Domain": FI,
        },
    ),
    ("intraday_A40", {"documentType": "A69", "processType": "A40", "psrType": "B19"}),
    ("day_ahead_no_psr", {"documentType": "A69", "processType": "A01"}),
]


def token() -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("ENTSOE_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("ENTSOE_TOKEN missing in .env")


def _ln(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(element: ET.Element, name: str) -> str | None:
    for el in element:
        if _ln(el.tag) == name:
            return (el.text or "").strip() or None
    return None


def summary(xml_text: str) -> dict[str, object]:
    root = ET.fromstring(xml_text)
    if _ln(root.tag) == "Acknowledgement_MarketDocument":
        code = next((el.text for el in root.iter() if _ln(el.tag) == "code"), "")
        text = next((el.text for el in root.iter() if _ln(el.tag) == "text"), "")
        return {"kind": "ack", "code": code, "text": (text or "")[:200]}
    periods: list[dict[str, object]] = []
    for series in (el for el in root.iter() if _ln(el.tag) == "TimeSeries"):
        unit = _child_text(series, "quantity_Measure_Unit.name")
        curve = _child_text(series, "curveType")
        for period in (el for el in series if _ln(el.tag) == "Period"):
            resolution = _child_text(period, "resolution")
            interval = next((el for el in period if _ln(el.tag) == "timeInterval"), None)
            start = _child_text(interval, "start") if interval is not None else None
            points = [el for el in period if _ln(el.tag) == "Point"]
            qty = [_child_text(p, "quantity") for p in points[:3]]
            periods.append(
                {
                    "unit": unit,
                    "curveType": curve,
                    "resolution": resolution,
                    "start": start,
                    "n_points": len(points),
                    "first_quantities": qty,
                }
            )
    return {"kind": "document", "periods": periods, "root": _ln(root.tag)}


def main() -> None:
    tok = token()
    # One recent day window (UTC).
    params_base = {
        "securityToken": tok,
        "in_Domain": FI,
        "periodStart": "202512100000",
        "periodEnd": "202512120000",
    }
    results: list[dict[str, object]] = []
    for name, extra in TRIES:
        time.sleep(DELAY)
        params = {**params_base, **extra}
        response = httpx.get(ENDPOINT, params=params, timeout=90)
        row: dict[str, object] = {"name": name, "status": response.status_code}
        if response.status_code == 200:
            try:
                row["parsed"] = summary(response.text)
                if not row["parsed"].get("periods"):
                    sample = OUT.parent / f"v14_{name}_sample.xml"
                    sample.write_text(response.text[:8000], encoding="utf-8")
            except ET.ParseError as exc:
                row["parse_error"] = str(exc)
        else:
            row["body"] = response.text[:400]
        results.append(row)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(results, indent=2), encoding="utf-8")
    for row in results:
        tail = row.get("parsed") or row.get("body", "")
        print(row["name"], row["status"], str(tail)[:120])


if __name__ == "__main__":
    main()
