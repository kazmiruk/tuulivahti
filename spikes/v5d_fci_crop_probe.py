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
DEFAULT_FCI_CANDIDATES = (
    "EO:EUM:DAT:0660",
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
    since = datetime.now(UTC) - timedelta(days=3)
    coll = store.get_collection(collection_id)
    product = next(iter(coll.search(dt=since)), None)
    if product is None:
        return {"collection": collection_id, "error": "no recent product"}
    props = dict(product.properties or {})
    size = getattr(product, "size", None) or props.get("size")
    chunks = props.get("chunks") or props.get("numberOfChunks")
    return {
        "collection": collection_id,
        "product_id": str(product),
        "properties_keys": sorted(props.keys()),
        "reported_size_bytes": size,
        "chunks": chunks,
        "roi_box_deg": BOX,
        "note": "Data Tailor ROI download not run in this probe; record metadata only.",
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
    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
