#!/usr/bin/env python3
"""V5d: probe FCI L1c product size and chunk metadata (M2).

Purpose: estimate MB per 10-minute crop and whether northern chunks can be fetched alone.
Inputs: EUMETSAT credentials; optional --collection (default EO:EUM:DAT:0660).
Outputs: `spikes/output/v5d_fci_crop_probe.json`.
Reference: docs/verification.md (V5d).
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import eumdac

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "spikes" / "output" / "v5d_fci_crop_probe.json"
# Candidate MTG FCI L1C collections (subscription may differ — pass ID as argv).
# 0660 is legacy/wrong for MTG; documented IDs: FDHSI 0662, HRFI 0665 (docs/sources.md).
DEFAULT_FCI_CANDIDATES = (
    "EO:EUM:DAT:0662",
    "EO:EUM:DAT:0665",
)
BOX = {"lon_min": 10.0, "lon_max": 35.0, "lat_min": 57.0, "lat_max": 71.0}


def read_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"')
    return env


def probe_collection(store: eumdac.DataStore, collection_id: str) -> dict | None:
    end = datetime.now(UTC)
    since = end - timedelta(days=1)
    coll = store.get_collection(collection_id)
    product = next(iter(coll.search(dtstart=since, dtend=end)), None)
    if product is None:
        return {"collection": collection_id, "error": "no recent product"}
    entries = list(getattr(product, "entries", []) or [])
    entry_sizes = [getattr(entry, "size", None) for entry in entries[:8]]
    total_bytes = sum(size for size in entry_sizes if isinstance(size, int))
    return {
        "collection": collection_id,
        "title": getattr(coll, "title", ""),
        "product_id": str(product),
        "entry_count": len(entries),
        "entry_sizes_sample": entry_sizes,
        "entries_total_bytes_sample": total_bytes or None,
        "sensing_start": getattr(product, "sensing_start", None),
        "ingested": getattr(product, "ingested", None),
        "roi_box_deg": BOX,
        "note": "FDHSI=0662, HRFI=0665; Data Tailor ROI not run in this probe.",
    }


def main() -> None:
    candidates = (
        (sys.argv[1],) if len(sys.argv) > 1 else DEFAULT_FCI_CANDIDATES
    )
    env = read_env()
    token = eumdac.AccessToken((env["EUMETSAT_KEY"], env["EUMETSAT_SECRET"]))
    store = eumdac.DataStore(token)
    errors: list[dict] = []
    record: dict | None = None
    for collection_id in candidates:
        try:
            record = probe_collection(store, collection_id)
        except Exception as exc:  # noqa: BLE001 — spike tries next collection
            errors.append({"collection": collection_id, "error": str(exc)})
            continue
        if record and "product_id" in record:
            break
    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = record or {"errors": errors}
    text = json.dumps(payload, indent=2, default=str)
    OUT.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
