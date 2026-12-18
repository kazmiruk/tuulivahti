#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""V19 spike: ENTSO-E 15.1 unavailability API shape for Finland (ZIP + biddingZone_Domain).

Reference: docs/verification.md (V20), M1 task 3.3.
Run: uv run spikes/v19_entsoe_unavailability.py
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "spikes" / "output" / "v19_entsoe_unavailability.json"
ENDPOINT = "https://web-api.tp.entsoe.eu/api"
FI = "10YFI-1--------U"
DELAY_S = 2.0


def read_token() -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("ENTSOE_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("ENTSOE_TOKEN missing")


def probe(token: str, doc: str, start: str, end: str) -> dict:
    params = {
        "securityToken": token,
        "documentType": doc,
        "biddingZone_Domain": FI,
        "periodStart": start,
        "periodEnd": end,
    }
    r = httpx.get(ENDPOINT, params=params, timeout=120)
    time.sleep(DELAY_S)
    result = {"documentType": doc, "http": r.status_code, "bytes": len(r.content)}
    if r.status_code == 200 and r.content.startswith(b"PK"):
        zf = zipfile.ZipFile(io.BytesIO(r.content))
        result["zip_files"] = len(zf.namelist())
        result["sample"] = zf.namelist()[:3]
    return result


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    token = read_token()
    start, end = "202511010000", "202511020000"
    rows = [probe(token, doc, start, end) for doc in ("A77", "A80")]
    OUT.write_text(json.dumps(rows, indent=1))
    for row in rows:
        print(row)


if __name__ == "__main__":
    main()
