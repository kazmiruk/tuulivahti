#!/usr/bin/env python3
"""V17 spike: compare replay settings without touching the stored nowcast.

Purpose: choose nowcast settings (training window, parameter grids) on the months before the
hold-out and report the hold-out separately, so the choice never sees the hold-out.
Inputs: the local store and `config/nowcast.yaml`; overrides as `--set key=value` (JSON values),
one run per `--variant name:key=value[,key=value]`.
Outputs: a table on stdout (MAE in MW by lead for the months before the hold-out and for the
hold-out); forecasts go to a temporary directory and are deleted.
Reference: docs/verification.md (V17), openspec/changes/m6-demo-prototype/design.md (D4).

Run: .venv/bin/python spikes/v17_replay_tuning.py --variant base: --variant tm2:train_months=2
"""

from __future__ import annotations

import argparse
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from tuulivahti.cli import _open_project
from tuulivahti.config import load_ecmwf_config, load_nowcast_config
from tuulivahti.engine.job import replay_job

LEADS = [15, 60, 120, 180, 360]


def parse_variant(text: str) -> tuple[str, dict[str, object]]:
    name, _, rest = text.partition(":")
    updates: dict[str, object] = {}
    for item in filter(None, rest.split(";")):
        key, _, value = item.partition("=")
        updates[key] = json.loads(value)
    return name, updates


def split_mae(metrics: pl.DataFrame, variant: str) -> dict[int, tuple[float, float]]:
    """MAE before the hold-out (derived from `all` and `holdout`) and in the hold-out."""
    out: dict[int, tuple[float, float]] = {}
    sub = metrics.filter(pl.col("variant") == variant)
    for lead in LEADS:
        a = sub.filter((pl.col("period") == "all") & (pl.col("lead_min") == lead))
        h = sub.filter((pl.col("period") == "holdout") & (pl.col("lead_min") == lead))
        if a.is_empty() or h.is_empty():
            continue
        na, ma = a["n"][0], a["mae_mw"][0]
        nh, mh = h["n"][0], h["mae_mw"][0]
        out[lead] = ((na * ma - nh * mh) / (na - nh), mh)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", action="append", required=True)
    parser.add_argument("--path", default=".")
    args = parser.parse_args()
    paths, _catalog, store, _plugins = _open_project(Path(args.path))
    base = load_nowcast_config(paths.config_dir / "nowcast.yaml")
    ecmwf = load_ecmwf_config(paths.config_dir / "ecmwf.yaml")
    now = datetime.now(UTC)
    print(
        "variant        variant-of-forecast   "
        + "  ".join(f"{lead:>4}min(pre|hold)" for lead in LEADS)
    )
    for text in args.variant:
        name, updates = parse_variant(text)
        cfg = base.model_copy(update=updates)
        with tempfile.TemporaryDirectory() as tmp:
            replay_job(store, Path(tmp), cfg, ecmwf, now=now, write_store=False)
            metrics = pl.read_parquet(Path(tmp) / "metrics.parquet")
            fits = json.loads((Path(tmp) / "fits.json").read_text())
        for variant in ["tv-kf", "persistence", "fg-da", "bg-curve"]:
            if name != "base" and variant != "tv-kf":
                continue
            result = split_mae(metrics, variant)
            cells = "  ".join(
                f"{result[lead][0]:>6.0f}|{result[lead][1]:<6.0f}"
                if lead in result
                else "      -     "
                for lead in LEADS
            )
            print(f"{name:<14} {variant:<20} {cells}")
        taus = sorted({int(f["tau_min"]) for f in fits if "tau_min" in f})
        print(f"{'':<14} fitted tau (min): {taus}")


if __name__ == "__main__":
    main()
