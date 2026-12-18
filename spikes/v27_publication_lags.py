#!/usr/bin/env python3
"""V27: publication lags for M8 inputs from the local store.

Purpose: measure when each series' value for delivery interval Q becomes knowable, as
`lag_s = availability_time − end(Q)`, using `issued_at_utc` for forecasts and the earliest
`ingested_at_utc` per interval for observations (live collector windows only when backfill
stamps obscure latency).
Inputs: store under `VAHTI_DATA_DIR`; `config/catalog.yaml`.
Outputs: `spikes/output/v27_publication_lags.json` and a summary on stdout.
Reference: docs/verification.md (V27); openspec/changes/m8-imbalance-direction/design.md (D2).
"""

from __future__ import annotations

import json
import statistics
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from tuulivahti.config import resolve_paths  # noqa: E402
from tuulivahti.data.catalog import Catalog, load_catalog  # noqa: E402
from tuulivahti.data.store import Store  # noqa: E402

OUT = ROOT / "spikes" / "output" / "v27_publication_lags.json"

# Candidate inputs and targets for M8 (design D2).
KEYS = [
    "calculated_imbalance",
    "mfrr_dominating_direction",
    "mfrr_activated_up",
    "mfrr_activated_down",
    "mfrr_price_up",
    "mfrr_price_down",
    "imbalance_price",
    "afrr_energy_vwap_up",
    "afrr_energy_vwap_down",
    "esett_imbalance_mwh",
    "esett_production_wind_mwh",
    "esett_production_total_mwh",
    "wind_actual_15m",
    "wind_actual_3m",
    "wind_fcst_fg_da",
    "wind_fcst_fg_rt",
    "da_price_fi",
    "nowcast_blend",
]

# Rows with ingest lag below this are treated as collector-era samples (not bulk backfill).
LIVE_LAG_MAX_S = 6 * 3600
# Ignore negative or huge issued-based lags when summarising forecast availability.
ISSUED_SANITY_MIN_S = -7 * 24 * 3600
ISSUED_SANITY_MAX_S = 7 * 24 * 3600


def _quantiles(seconds: list[float]) -> dict[str, float | None]:
    if not seconds:
        return {"n": 0, "min": None, "median": None, "p95": None, "max": None}
    ordered = sorted(seconds)
    p95_idx = max(0, int(0.95 * (len(ordered) - 1)))
    return {
        "n": len(ordered),
        "min": ordered[0],
        "median": statistics.median(ordered),
        "p95": ordered[p95_idx],
        "max": ordered[-1],
    }


def lag_from_ingested(frame: pl.DataFrame) -> list[float]:
    if frame.is_empty():
        return []
    per_end = (
        frame.with_columns(
            (pl.col("ingested_at_utc") - pl.col("ts_end_utc")).dt.total_seconds().alias("lag_s")
        )
        .group_by("ts_end_utc")
        .agg(pl.col("lag_s").min().alias("lag_s"))
    )
    live = per_end.filter((pl.col("lag_s") >= 0) & (pl.col("lag_s") <= LIVE_LAG_MAX_S))
    return live["lag_s"].to_list()


def lag_from_issued_forecast(frame: pl.DataFrame) -> list[float]:
    if frame.is_empty() or frame["issued_at_utc"].null_count() == frame.height:
        return []
    with_lag = frame.filter(pl.col("issued_at_utc").is_not_null()).with_columns(
        (pl.col("issued_at_utc") - pl.col("ts_end_utc")).dt.total_seconds().alias("lag_s")
    )
    sane = with_lag.filter(
        (pl.col("lag_s") >= ISSUED_SANITY_MIN_S) & (pl.col("lag_s") <= ISSUED_SANITY_MAX_S)
    )
    return sane["lag_s"].to_list()


def analyse_key(store: Store, catalog: Catalog, key: str) -> dict[str, object]:
    try:
        entry = catalog.get(key)
    except KeyError:
        return {"key": key, "status": "missing_catalogue"}
    try:
        frame = store.read(key)
    except Exception as exc:  # noqa: BLE001 — spike reports read failures
        return {"key": key, "status": "read_error", "detail": str(exc)}
    if frame.is_empty():
        return {"key": key, "status": "no_rows"}

    result: dict[str, object] = {
        "key": key,
        "forecast": entry.forecast,
        "snapshot": entry.snapshot,
        "issue_rule": entry.issue_rule,
        "resolution_s": entry.resolution_s,
        "status": "measured",
    }
    ingested_lags = lag_from_ingested(frame)
    issued_lags = lag_from_issued_forecast(frame)
    result["ingested_lag_live_window_s"] = _quantiles(ingested_lags)
    result["issued_minus_end_s"] = _quantiles(issued_lags)

    if entry.forecast and issued_lags:
        result["recommended_lag_s"] = max(0.0, float(statistics.median(issued_lags)))
        result["lag_basis"] = "issued_at_utc"
    elif ingested_lags:
        result["recommended_lag_s"] = float(statistics.median(ingested_lags))
        result["lag_basis"] = "ingested_at_utc (live window)"
    elif entry.key in ("wind_actual_15m", "wind_actual_3m"):
        result["recommended_lag_s"] = 22 * 60 if entry.key == "wind_actual_15m" else 6 * 60
        result["lag_basis"] = "V16 default (no live ingested sample in store)"
        result["status"] = "assumed"
    elif entry.key in ("wind_fcst_fg_da", "da_price_fi"):
        result["recommended_lag_s"] = 0.0
        result["lag_basis"] = "day_ahead auction (12:00 Helsinki D-1; known at cycle T)"
        result["status"] = "rule"
    elif entry.key.startswith("esett_"):
        result["recommended_lag_s"] = 45 * 60
        result["lag_basis"] = (
            "assumption: eSett preliminary ~45 min "
            "(bulk backfill stamps one issued_at_utc; need live `vahti update` revisions to measure)"
        )
        result["status"] = "assumed"
        result["store_rows"] = frame.height
    else:
        result["recommended_lag_s"] = None
        result["lag_basis"] = "unknown — ask human"
        result["status"] = "unknown"

    if entry.key == "nowcast_blend":
        replay = frame.filter(pl.col("quality_flag") == "replay")
        result["replay_rows"] = replay.height
        result["note"] = "use replay rows only; issued_at_utc is cycle time"
    return result


def main() -> None:
    paths = resolve_paths(ROOT)
    catalog = load_catalog(paths.config_dir / "catalog.yaml")
    store = Store(paths.data_dir, catalog)
    since = datetime.now(UTC) - timedelta(days=14)
    report = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "live_ingest_window_max_s": LIVE_LAG_MAX_S,
        "store_sample_since_utc": since.isoformat(),
        "series": [analyse_key(store, catalog, key) for key in KEYS],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    for row in report["series"]:
        key = row.get("key")
        status = row.get("status")
        rec = row.get("recommended_lag_s")
        basis = row.get("lag_basis", "")
        print(f"{key}: {status} recommended_lag_s={rec} ({basis})")


if __name__ == "__main__":
    main()
