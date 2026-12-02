"""Tests for the satellite coverage gate (M6 task 2b.2), on synthetic counts only.

Spec: openspec/changes/m6-demo-prototype/specs/satellite-winds/spec.md (coverage gate).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest
from pydantic import ValidationError

from tuulivahti.config import AmvConfig, AmvGate
from tuulivahti.engine.amv_gate import coverage_gate

START = datetime(2026, 10, 1, tzinfo=UTC)


def counts(per_slot: list[tuple[str, float, float]], slots: int) -> pl.DataFrame:
    """Rows for `slots` slots from (box, low, mid) triples valid for every slot."""
    rows = []
    for i in range(slots):
        ts = START + timedelta(minutes=30 * i)
        for box, low, mid in per_slot:
            rows.append(("amv_count_low", box, ts, low))
            rows.append(("amv_count_mid", box, ts, mid))
    return pl.DataFrame(
        rows,
        schema={
            "key": pl.String,
            "entity_id": pl.String,
            "ts_start_utc": pl.Datetime("us", "UTC"),
            "value": pl.Float64,
        },
        orient="row",
    )


def test_coverage_gate__go_when_enough_slots_hold_enough_vectors():
    cfg = AmvConfig()
    frame = counts([("finland", 1.0, 2.0), ("upwind", 3.0, 4.0)], slots=96)
    result = coverage_gate(frame, cfg, start=START, end=START + timedelta(days=2))
    assert result["decision"]["share"] == 1.0  # 10 vectors per slot, limit 5
    assert result["go"] is True
    assert result["missing_slots"] == 0 and result["stored_slots"] == 96
    assert result["boxes"]["finland"]["share"] == 0.0  # 3 vectors in Finland alone


def test_coverage_gate__no_go_when_dark_hours_are_thin():
    cfg = AmvConfig()
    day = counts([("finland", 5.0, 5.0)], slots=96)
    # keep full coverage only in the daylight hours 08-14 UTC, thin elsewhere
    thin = day.with_columns(
        pl.when(pl.col("ts_start_utc").dt.hour().is_between(8, 14, closed="left"))
        .then(pl.col("value"))
        .otherwise(0.5)
        .alias("value")
    )
    result = coverage_gate(thin, cfg, start=START, end=START + timedelta(days=2))
    assert result["decision"]["share_day"] == 1.0
    assert result["decision"]["share_other"] == 0.0
    assert result["go"] is False


def test_coverage_gate__missing_slots_are_not_covered_and_are_reported():
    cfg = AmvConfig()
    frame = counts([("finland", 10.0, 0.0)], slots=40)
    result = coverage_gate(frame, cfg, start=START, end=START + timedelta(days=1))
    assert result["expected_slots"] == 48
    assert result["stored_slots"] == 40
    assert result["missing_slots"] == 8


def test_coverage_gate__empty_store_is_no_go():
    result = coverage_gate(
        counts([], slots=0), AmvConfig(), start=START, end=START + timedelta(days=1)
    )
    assert result["go"] is False and result["stored_slots"] == 0


def test_coverage_gate__by_month_lists_shares():
    frame = counts([("finland", 6.0, 0.0)], slots=48)
    result = coverage_gate(frame, AmvConfig(), start=START, end=START + timedelta(days=1))
    assert result["decision"]["by_month"][0]["month"] == "2026-10"
    assert result["decision"]["by_month"][0]["share"] == 1.0


def test_coverage_gate__config_rejects_unknown_box_and_bad_hours():
    with pytest.raises(ValidationError):
        AmvConfig(gate=AmvGate(decision_boxes=["nowhere"]))
    with pytest.raises(ValidationError):
        AmvGate(day_hours_utc=(14, 8))
