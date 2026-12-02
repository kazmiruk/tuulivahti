#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""V13 spike: eSett imbalance fee level and history for Finland (no API key needed).

Purpose: find the fee term of the settlement formula `C = Δ × (P_da − P_imb) + fee × |Δ|`.
Inputs: eSett Open Data `GET https://api.opendata.esett.com/EXP05/History?country=FI&fee=<CODE>`.
Outputs: printed table of fee periods and `spikes/output/v13_esett_fees.json` (git-ignored).
Reference: docs/verification.md#v13-esett-imbalance-fee, docs/sources.md (eSett),
openspec/changes/m0-markets-core/design.md (D6).

Run: uv run spikes/v13_esett_fee.py
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx

BASE = "https://api.opendata.esett.com"
OUTPUT = Path(__file__).resolve().parent / "output"
FEES = ["IMBALANCE_FEE", "REGULATION_IMBALANCE_FEE", "HOURLY_IMBALANCE_FEE", "VOLUME_FEE"]


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    result: dict[str, list[dict]] = {}
    for code in FEES:
        r = httpx.get(f"{BASE}/EXP05/History", params={"country": "FI", "fee": code}, timeout=30)
        r.raise_for_status()
        rows = r.json() if r.content else []
        result[code] = rows
        print(f"\n== FI {code}: {len(rows)} period(s); valid from (UTC) -> value")
        for row in sorted(rows, key=lambda x: x["timestampUTC"]):
            print(f"  {row['timestampUTC']}  {row['value']}")
        time.sleep(1)  # be polite; the API states no limit
    (OUTPUT / "v13_esett_fees.json").write_text(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
