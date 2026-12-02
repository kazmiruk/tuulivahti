"""Satellite coverage gate: are there enough Meteosat wind vectors to use them at all?

Purpose: decide, from counts and not from opinion, whether the satellite wind may be tried as a
second observation in the nowcast filter (design D10) and show how thin the coverage is.
Inputs: the series `amv_count_low` and `amv_count_mid` (vectors with QI1 at or above the limit, per
slot, box and layer; entity = box name) and the gate settings of `config/amv.yaml`.
Outputs: `coverage_gate` returns a dictionary: per box and for the decision boxes together the
share of slots with at least `min_vectors` vectors (all hours, daylight hours, other hours, per
month), the stored and expected slot counts, and the verdict `go`. `run_gate` also writes it to
`data/nowcast/amv_gate.json`.
How: for each stored slot the counts of both layers are added; the decision boxes are added
together (the weather over Finland comes from the upwind box). A slot is covered when the sum is at
least `min_vectors`. Verdict: the share of covered slots must reach `min_share` both inside and
outside `day_hours_utc`. Slots for which no product exists (no row) are not counted as covered
and are reported as `missing_slots`.
Explained in: openspec/changes/m6-demo-prototype/design.md (D10) and docs/verification.md (V5a).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl

from tuulivahti.config import AmvConfig

KEYS = ("amv_count_low", "amv_count_mid")
SLOT = timedelta(minutes=30)


def _shares(slots: pl.DataFrame, min_vectors: int, day: tuple[int, int]) -> dict[str, Any]:
    """Shares of covered slots from a frame with columns ts, n (vectors in the slot)."""
    if slots.is_empty():
        return {"slots": 0, "share": None, "share_day": None, "share_other": None, "by_month": []}
    flagged = slots.with_columns(
        (pl.col("n") >= min_vectors).alias("covered"),
        pl.col("ts").dt.hour().is_between(day[0], day[1], closed="left").alias("is_day"),
        pl.col("ts").dt.strftime("%Y-%m").alias("month"),
    )

    def share(frame: pl.DataFrame) -> float | None:
        return round(float(frame["covered"].mean()), 4) if frame.height else None

    by_month = [
        {
            "month": month,
            "slots": part.height,
            "share": share(part),
            "median_vectors": float(part["n"].median()),
        }
        for (month,), part in flagged.group_by("month", maintain_order=True)
    ]
    return {
        "slots": flagged.height,
        "share": share(flagged),
        "share_day": share(flagged.filter(pl.col("is_day"))),
        "share_other": share(flagged.filter(~pl.col("is_day"))),
        "median_vectors": float(flagged["n"].median()),
        "by_month": by_month,
    }


def coverage_gate(
    counts: pl.DataFrame, cfg: AmvConfig, *, start: datetime, end: datetime
) -> dict[str, Any]:
    """Coverage statistics and the verdict for `[start, end)` from stored count rows.

    `counts` has the columns key, entity_id, ts_start_utc, value.
    """
    gate = cfg.gate
    rows = counts.filter(pl.col("key").is_in(KEYS)).with_columns(
        pl.col("value").fill_null(0.0), pl.col("ts_start_utc").alias("ts")
    )
    expected = int((end - start) / SLOT)
    per_box: dict[str, dict[str, Any]] = {}
    for box in cfg.boxes:
        part = rows.filter(pl.col("entity_id") == box).group_by("ts").agg(pl.col("value").sum())
        per_box[box] = _shares(
            part.rename({"value": "n"}).sort("ts"), gate.min_vectors, gate.day_hours_utc
        )
    decision = (
        rows.filter(pl.col("entity_id").is_in(gate.decision_boxes))
        .group_by("ts")
        .agg(pl.col("value").sum())
        .rename({"value": "n"})
        .sort("ts")
    )
    combined = _shares(decision, gate.min_vectors, gate.day_hours_utc)
    stored = combined["slots"]
    share_day, share_other = combined["share_day"], combined["share_other"]
    go = (
        share_day is not None
        and share_other is not None
        and share_day >= gate.min_share
        and share_other >= gate.min_share
    )
    boxes = " + ".join(gate.decision_boxes)
    return {
        "start": start.astimezone(UTC).isoformat(),
        "end": end.astimezone(UTC).isoformat(),
        "min_vectors": gate.min_vectors,
        "min_share": gate.min_share,
        "day_hours_utc": list(gate.day_hours_utc),
        "qi_min": cfg.qi_min,
        "decision_boxes": list(gate.decision_boxes),
        "expected_slots": expected,
        "stored_slots": stored,
        "missing_slots": max(expected - stored, 0),
        "boxes": per_box,
        "decision": combined,
        "go": bool(go),
        "rule": (
            f"go if at least {gate.min_share:.0%} of the slots hold {gate.min_vectors} or more "
            f"vectors (QI1 >= {cfg.qi_min:g}, low and middle layer) in {boxes}, "
            f"both inside {gate.day_hours_utc[0]:02d}-{gate.day_hours_utc[1]:02d} UTC "
            "and outside it"
        ),
    }


def run_gate(
    con: Any, cfg: AmvConfig, *, start: datetime, end: datetime, out: Path | None = None
) -> dict[str, Any]:
    """Read the counts from the store connection, compute the gate and optionally write it."""
    arrow = con.sql(
        "SELECT key, entity_id, ts_start_utc, value FROM series WHERE key IN "
        "('amv_count_low', 'amv_count_mid') AND ts_start_utc >= ? AND ts_start_utc < ?",
        params=[start, end],
    ).to_arrow_table()
    result = coverage_gate(pl.from_arrow(arrow), cfg, start=start, end=end)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result
