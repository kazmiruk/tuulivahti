#!/usr/bin/env python3
"""V28: base rates and naive direction persistence skill for M8.

Purpose: distribution of mFRR dominating direction and spread sign; persistence skill at
15/30/60/120 min leads using publication lags from V27 defaults.
Inputs: local store; `spikes/output/v27_publication_lags.json` if present for lags.
Outputs: `spikes/output/v28_imbalance_base_rates.json`.
Reference: docs/verification.md (V28).
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from tuulivahti.config import resolve_paths  # noqa: E402
from tuulivahti.data.catalog import load_catalog  # noqa: E402
from tuulivahti.data.store import Store  # noqa: E402

OUT = ROOT / "spikes" / "output" / "v28_imbalance_base_rates.json"
V27 = ROOT / "spikes" / "output" / "v27_publication_lags.json"
LEADS_MIN = (15, 30, 60, 120)
HELSINKI = ZoneInfo("Europe/Helsinki")
MFRR_ENERGY_FROM = datetime(2025, 3, 4, tzinfo=UTC)
PRICING_CHANGE_FROM = datetime(2026, 6, 1, tzinfo=UTC)


def load_lag(key: str, default_s: float) -> float:
    if not V27.is_file():
        return default_s
    data = json.loads(V27.read_text(encoding="utf-8"))
    for row in data.get("series", []):
        if row.get("key") != key:
            continue
        rec = row.get("recommended_lag_s")
        if rec is not None:
            return float(rec)
    return default_s


def regime(ts: datetime) -> str:
    if ts >= PRICING_CHANGE_FROM:
        return "pricing_2026_06_on"
    if ts >= MFRR_ENERGY_FROM:
        return "mfrr_energy_from_2025_03"
    return "before_mfrr_energy"


def quarter_frame(store: Store) -> pl.DataFrame:
    direction = store.read("mfrr_dominating_direction").select(
        pl.col("ts_start_utc").alias("target_start_utc"),
        pl.col("value").alias("direction"),
    )
    imb = store.read("imbalance_price").select(
        pl.col("ts_start_utc").alias("target_start_utc"),
        pl.col("value").alias("p_imb"),
    )
    da = store.read("da_price_fi").select(
        pl.col("ts_start_utc").alias("target_start_utc"),
        pl.col("value").alias("p_da"),
    )
    base = direction.join(imb, on="target_start_utc", how="inner").join(
        da, on="target_start_utc", how="inner"
    )
    base = base.with_columns((pl.col("p_imb") - pl.col("p_da")).alias("spread"))
    return base.with_columns(
        pl.when(pl.col("spread") > 0)
        .then(1)
        .when(pl.col("spread") < 0)
        .then(-1)
        .otherwise(0)
        .alias("spread_sign"),
        pl.col("target_start_utc").dt.convert_time_zone("Europe/Helsinki").alias("ts_helsinki"),
    ).with_columns(
        pl.col("ts_helsinki").dt.month().alias("month"),
        pl.col("ts_helsinki").dt.hour().alias("hour"),
        pl.col("target_start_utc").map_elements(regime, return_dtype=pl.Utf8).alias("regime"),
    )


def persistence_skill(
    direction_hist: pl.DataFrame, lag_s: float, lead_min: int
) -> dict[str, float | int]:
    """Skill of last published direction at T for target Q."""
    hist = direction_hist.with_columns(
        (pl.col("ts_end_utc") + pl.duration(seconds=lag_s)).alias("available_at"),
        pl.col("value").alias("direction"),
    ).select("target_start_utc", "available_at", "direction")
    hist = hist.rename({"target_start_utc": "hist_start"})
    targets = direction_hist.select(
        pl.col("ts_start_utc").alias("target_start_utc"),
        pl.col("value").alias("actual_direction"),
    ).with_columns(
        (pl.col("target_start_utc") - pl.duration(minutes=lead_min)).alias("issue_time"),
    )
    joined = targets.join_asof(
        hist.sort("available_at"),
        left_on="issue_time",
        right_on="available_at",
        strategy="backward",
    )
    valid = joined.filter(pl.col("direction").is_not_null())
    if valid.is_empty():
        return {"n": 0, "accuracy": 0.0, "base_rate_accuracy": 0.0}
    acc = (valid["direction"] == valid["actual_direction"]).mean()
    mode = valid["actual_direction"].mode().first()
    base = (valid["actual_direction"] == mode).mean() if mode is not None else 0.0
    return {"n": valid.height, "accuracy": float(acc), "base_rate_accuracy": float(base)}


def main() -> None:
    paths = resolve_paths(ROOT)
    store = Store(paths.data_dir, load_catalog(paths.config_dir / "catalog.yaml"))
    quarters = quarter_frame(store)
    dir_lag = load_lag("mfrr_dominating_direction", 3 * 3600.0)
    dir_raw = store.read("mfrr_dominating_direction").with_columns(
        pl.col("ts_start_utc").alias("target_start_utc"),
        pl.col("ts_end_utc"),
    )

    dist = (
        quarters.group_by("regime", "month", "hour")
        .agg(
            pl.len().alias("n"),
            pl.col("direction").mean().alias("mean_direction"),
            (pl.col("spread_sign") == 1).mean().alias("share_spread_positive"),
        )
        .sort("regime", "month", "hour")
    )

    skills = []
    for lead in LEADS_MIN:
        skills.append(
            {"lead_min": lead, **persistence_skill(dir_raw, dir_lag, lead)},
        )

    summary = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "direction_lag_s_used": dir_lag,
        "quarters": quarters.height,
        "from_utc": quarters["target_start_utc"].min(),
        "to_utc": quarters["target_start_utc"].max(),
        "overall_direction_counts": quarters["direction"].value_counts().to_dicts(),
        "overall_spread_sign_counts": quarters["spread_sign"].value_counts().to_dicts(),
        "persistence_direction_skill": skills,
        "regime_hour_month_rows": dist.head(200).to_dicts(),
        "note_pricing_regime": "pricing_2026_06_on empty until data after 2026-06-01",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(summary, default=str, indent=2), encoding="utf-8")
    print(f"quarters={summary['quarters']} dir_lag_s={dir_lag}")
    for row in skills:
        print(
            f"lead {row['lead_min']} min: n={row['n']} "
            f"acc={row['accuracy']:.3f} base={row['base_rate_accuracy']:.3f}"
        )


if __name__ == "__main__":
    main()
