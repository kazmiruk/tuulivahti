#!/usr/bin/env python3
"""V5d: probe FCI L1c product size and Data Tailor ROI crop (M2).

Purpose: estimate MB per 10-minute crop and whether server-side ROI beats full download.
Inputs: EUMETSAT credentials; optional collection argv; flags `--tailor`, `--filter`.
Outputs: `spikes/output/v5d_fci_crop_probe.json`.
Reference: docs/verification.md (V5d).
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import eumdac
from eumdac.tailor_models import Chain

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "spikes" / "output" / "v5d_fci_crop_probe.json"
DEFAULT_FCI_CANDIDATES = (
    "EO:EUM:DAT:0662",
    "EO:EUM:DAT:0665",
)
BOX = {"lon_min": 10.0, "lon_max": 35.0, "lat_min": 57.0, "lat_max": 71.0}
# Data Tailor product id (not the Data Store `product_type` string on the netCDF).
TAILOR_PRODUCT_BY_COLLECTION = {
    "EO:EUM:DAT:0662": "FCIL1FDHSI",
}
DEFAULT_TAILOR_FILTER = "fcil1fdhsi_2km"


def read_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"')
    return env


def nswe_list(box: dict[str, float]) -> list[float]:
    return [box["lat_max"], box["lat_min"], box["lon_min"], box["lon_max"]]


def fetch_recent_product(
    store: eumdac.DataStore, collection_id: str
) -> eumdac.product.Product | None:
    end = datetime.now(UTC)
    since = end - timedelta(days=1)
    coll = store.get_collection(collection_id)
    return next(iter(coll.search(dtstart=since, dtend=end)), None)


def probe_metadata(
    store: eumdac.DataStore, collection_id: str, product: eumdac.product.Product
) -> dict:
    coll = store.get_collection(collection_id)
    entries = list(getattr(product, "entries", []) or [])
    entry_sizes = [getattr(entry, "size", None) for entry in entries[:8]]
    total_bytes = sum(size for size in entry_sizes if isinstance(size, int))
    full_bytes = getattr(product, "file_size", None) or getattr(product, "size", None)
    return {
        "collection": collection_id,
        "title": getattr(coll, "title", ""),
        "product_id": str(product),
        "product_type": getattr(product, "product_type", None),
        "format": getattr(product, "format", None),
        "entry_count": len(entries),
        "entry_sizes_sample": entry_sizes,
        "entries_total_bytes_sample": total_bytes or None,
        "reported_full_disk_bytes": int(full_bytes) if isinstance(full_bytes, int) else None,
        "sensing_start": getattr(product, "sensing_start", None),
        "ingested": getattr(product, "ingested", None),
        "roi_box_deg": BOX,
    }


def measure_download_bytes(job: eumdac.customisation.Customisation) -> tuple[int, str]:
    output_name = next(iter(job.outputs))
    total = 0
    with job.stream_output_iter_content(output_name) as chunks:
        for chunk in chunks:
            total += len(chunk)
    return total, output_name


def run_tailor_crop(
    *,
    product: eumdac.product.Product,
    tailor: eumdac.DataTailor,
    tailor_product: str,
    filter_id: str,
    timeout_s: float,
    download: bool,
) -> dict:
    roi = {"name": "tuulivahti_fi_v5d", "NSWE": nswe_list(BOX)}
    filt = tailor.filters.read(filter_id)
    chain = Chain(
        product=tailor_product,
        format="netcdf4",
        name="tuulivahti_v5d_roi",
        roi=roi,
        filter=filt,
    )
    job = tailor.new_customisation(product, chain)
    deadline = time.time() + timeout_s
    while job.status not in ("DONE", "FAILED", "KILLED") and time.time() < deadline:
        time.sleep(5)
    result: dict = {
        "tailor_product": tailor_product,
        "filter_id": filter_id,
        "filter_name": filt.name,
        "status": job.status,
        "processing_duration_s": job.duration,
        "customisation_id": str(job),
    }
    try:
        if job.status == "DONE":
            if download:
                nbytes, output_name = measure_download_bytes(job)
                result["output_name"] = output_name
                result["download_bytes"] = nbytes
                result["download_mb"] = round(nbytes / 1e6, 2)
            else:
                result["outputs"] = list(job.outputs)
        elif job.status in ("FAILED", "KILLED"):
            result["log_tail"] = job.logfile[-2000:]
    finally:
        job.delete()
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "collection",
        nargs="?",
        help="Data Store collection (default: try 0662 then 0665).",
    )
    parser.add_argument(
        "--tailor",
        action="store_true",
        help="Run Data Tailor ROI + filter job and optionally measure download size.",
    )
    parser.add_argument(
        "--filter",
        default=DEFAULT_TAILOR_FILTER,
        help=f"Data Tailor filter id (default {DEFAULT_TAILOR_FILTER}).",
    )
    parser.add_argument(
        "--no-download",
        action="store_true",
        help="With --tailor: do not stream the tailor output (job metadata only).",
    )
    parser.add_argument(
        "--timeout-s",
        type=float,
        default=600.0,
        help="Max wait for tailor job (default 600 s).",
    )
    args = parser.parse_args()
    candidates = (args.collection,) if args.collection else DEFAULT_FCI_CANDIDATES

    env = read_env()
    token = eumdac.AccessToken((env["EUMETSAT_KEY"], env["EUMETSAT_SECRET"]))
    store = eumdac.DataStore(token)
    errors: list[dict] = []
    record: dict | None = None
    product: eumdac.product.Product | None = None
    collection_id = ""
    for coll_id in candidates:
        collection_id = coll_id
        try:
            product = fetch_recent_product(store, coll_id)
            if product is None:
                errors.append({"collection": coll_id, "error": "no recent product"})
                continue
            record = probe_metadata(store, coll_id, product)
            break
        except Exception as exc:  # noqa: BLE001 — spike tries next collection
            errors.append({"collection": coll_id, "error": str(exc)})

    if record and product and args.tailor:
        tailor_product = TAILOR_PRODUCT_BY_COLLECTION.get(collection_id)
        if tailor_product is None:
            record["tailor"] = {"error": f"no tailor product mapping for {collection_id}"}
        else:
            tailor = eumdac.DataTailor(token)
            record["tailor"] = run_tailor_crop(
                product=product,
                tailor=tailor,
                tailor_product=tailor_product,
                filter_id=args.filter,
                timeout_s=args.timeout_s,
                download=not args.no_download,
            )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = record or {"errors": errors}
    text = json.dumps(payload, indent=2, default=str)
    OUT.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
