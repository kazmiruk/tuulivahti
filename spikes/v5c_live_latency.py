#!/usr/bin/env python3
"""V5c: poll EUMETSAT Data Store for first-seen time vs nominal slot (M2).

Purpose: measure live publication latency for AMV (EO:EUM:DAT:0998) and optional FCI L1c
collections; complements archive `ingested` from V5b.
Inputs: EUMETSAT_KEY and EUMETSAT_SECRET in `.env`; network access.
Outputs: `spikes/output/v5c_live_latency.jsonl` (one line per first-seen product) and
`spikes/output/v5c_live_latency_summary.json` on exit (p50/p95 by collection).
Usage:
  python spikes/v5c_live_latency.py --days 3 --interval-s 120
Run on the VM for multi-day samples: deploy/vm/vahti-spike-v5c.service.
Reference: docs/verification.md (V5c).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

import eumdac

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "spikes" / "output" / "v5c_live_latency.jsonl"
SUMMARY = ROOT / "spikes" / "output" / "v5c_live_latency_summary.json"
AMV_COLLECTION = "EO:EUM:DAT:0998"
# MTG FCI L1C full-disk (verify in catalogue); override with --fci-collection.
DEFAULT_FCI = "EO:EUM:DAT:0660"


def read_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"')
    return env


def nominal_end(product: eumdac.product.Product) -> dt.datetime | None:
    """Best-effort slot end from product title or properties."""
    props = product.properties or {}
    for key in ("date", "start", "beginningDateTime", "startDateTime"):
        raw = props.get(key)
        if not raw:
            continue
        try:
            moment = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=dt.UTC)
            return moment + dt.timedelta(minutes=30)
        except ValueError:
            continue
    return None


def poll_collection(
    store: eumdac.DataStore,
    collection_id: str,
    seen: set[str],
    log_handle,
    lags: list[float],
) -> None:
    coll = store.get_collection(collection_id)
    now = dt.datetime.now(dt.UTC)
    window_start = now - dt.timedelta(hours=2)
    for product in coll.search(dtstart=window_start, dtend=now):
        pid = str(product)
        if pid in seen:
            continue
        seen.add(pid)
        first_seen = dt.datetime.now(dt.UTC)
        end = nominal_end(product)
        lag_s = (first_seen - end).total_seconds() if end else None
        if lag_s is not None:
            lags.append(lag_s)
        record = {
            "collection": collection_id,
            "product_id": pid,
            "first_seen_utc": first_seen.isoformat(),
            "nominal_end_utc": end.isoformat() if end else None,
            "lag_s": lag_s,
        }
        log_handle.write(json.dumps(record) + "\n")
        log_handle.flush()
        print(json.dumps(record))


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = int(round((p / 100.0) * (len(ordered) - 1)))
    return ordered[index]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=float, default=3.0)
    parser.add_argument("--interval-s", type=float, default=120.0)
    parser.add_argument(
        "--fci-collection",
        default="",
        help=f"FCI L1c collection id (empty = AMV only; default candidate was {DEFAULT_FCI})",
    )
    args = parser.parse_args()
    env = read_env()
    token = eumdac.AccessToken((env["EUMETSAT_KEY"], env["EUMETSAT_SECRET"]))
    store = eumdac.DataStore(token)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + args.days * 86400.0
    seen_amv: set[str] = set()
    seen_fci: set[str] = set()
    lags_amv: list[float] = []
    lags_fci: list[float] = []
    collections = [(AMV_COLLECTION, seen_amv, lags_amv)]
    if args.fci_collection:
        collections.append((args.fci_collection, seen_fci, lags_fci))
    with OUT.open("a", encoding="utf-8") as log_handle:
        while time.time() < deadline:
            for coll_id, seen, lags in collections:
                try:
                    poll_collection(store, coll_id, seen, log_handle, lags)
                except Exception as exc:  # noqa: BLE001 — spike logs and continues
                    print(f"poll error {coll_id}: {exc}", file=sys.stderr)
            time.sleep(args.interval_s)
    summary = {
        "ended_utc": dt.datetime.now(dt.UTC).isoformat(),
        "days": args.days,
        "interval_s": args.interval_s,
        "amv": {
            "n": len(lags_amv),
            "p50_s": percentile(lags_amv, 50),
            "p95_s": percentile(lags_amv, 95),
        },
        "fci": {
            "collection": args.fci_collection,
            "n": len(lags_fci),
            "p50_s": percentile(lags_fci, 50),
            "p95_s": percentile(lags_fci, 95),
        },
    }
    SUMMARY.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("summary", json.dumps(summary))


if __name__ == "__main__":
    main()
