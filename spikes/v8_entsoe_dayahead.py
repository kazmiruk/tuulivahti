"""Spike V8: ENTSO-E day-ahead prices (A44) for Finland across the 15-minute switch.

Purpose: record the resolution and the encoding of the Finnish day-ahead price before the
ENTSO-E plugin depends on them (M0 section 4.1; docs/verification.md V8).
Inputs: ENTSOE_TOKEN from `.env`. One request per window, sequential; the token is passed as a
query parameter and is never printed or written to the output.
Outputs: `spikes/output/v8_entsoe_a44.json` with, per window, the periods, resolutions, point
counts, currency and unit, and the first and last points (price and time).
Reference: docs/sources.md (ENTSO-E), docs/verification.md (V8).
"""

from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "spikes" / "output" / "v8_entsoe_a44.json"
ENDPOINT = "https://web-api.tp.entsoe.eu/api"
FI_BIDDING_ZONE = "10YFI-1--------U"
NS = {"ns": "urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3"}
# Windows around the day-ahead change to 15-minute products (SDAC, 1 October 2025).
WINDOWS = [
    ("2025-09-28", "2025-10-03"),
    ("2025-10-05", "2025-10-08"),
    ("2026-06-01", "2026-06-04"),
]
DELAY_S = 2.0


def read_token() -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("ENTSOE_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("ENTSOE_TOKEN is not set in .env")


def fetch(token: str, start: str, end: str) -> str:
    params = {
        "securityToken": token,
        "documentType": "A44",
        "in_Domain": FI_BIDDING_ZONE,
        "out_Domain": FI_BIDDING_ZONE,
        "periodStart": start.replace("-", "") + "0000",
        "periodEnd": end.replace("-", "") + "0000",
    }
    for attempt in range(1, 4):
        response = httpx.get(ENDPOINT, params=params, timeout=90)
        if response.status_code == 200:
            return response.text
        if response.status_code < 500 and response.status_code != 429:
            break
        time.sleep(DELAY_S * 5 * attempt)  # gateway timeouts (HTTP 599) are transient
    # Do not echo the URL: it carries the token.
    return f"HTTP {response.status_code}: {response.text[:300]}"


def parse(xml_text: str) -> dict[str, object]:
    root = ET.fromstring(xml_text)
    summary: dict[str, object] = {"periods": []}
    for series in root.findall("ns:TimeSeries", NS):
        currency = series.findtext("ns:currency_Unit.name", namespaces=NS)
        unit = series.findtext("ns:price_Measure_Unit.name", namespaces=NS)
        for period in series.findall("ns:Period", NS):
            resolution = period.findtext("ns:resolution", namespaces=NS)
            start = period.findtext("ns:timeInterval/ns:start", namespaces=NS)
            end = period.findtext("ns:timeInterval/ns:end", namespaces=NS)
            points = period.findall("ns:Point", NS)
            values = [
                (
                    p.findtext("ns:position", namespaces=NS),
                    p.findtext("ns:price.amount", namespaces=NS),
                )
                for p in points
            ]
            summary["periods"].append(
                {
                    "start": start,
                    "end": end,
                    "resolution": resolution,
                    "points": len(points),
                    "currency": currency,
                    "unit": unit,
                    "first": values[:2],
                    "last": values[-2:],
                }
            )
    return summary


def main() -> None:
    token = read_token()
    result: dict[str, object] = {}
    for start, end in WINDOWS:
        text = fetch(token, start, end)
        key = f"{start}..{end}"
        if text.startswith("HTTP") or "<" not in text[:200]:
            result[key] = {"error": text[:300]}
        else:
            namespace = re.search(r'xmlns="([^"]+)"', text)
            result[key] = parse(text)
            result[key]["namespace"] = namespace.group(1) if namespace else None
        print(key, json.dumps(result[key], ensure_ascii=False)[:400], flush=True)
        time.sleep(DELAY_S)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
