"""Fleet background wind: the weather model's mean 100 m wind over the fleet, as known at a cutoff.

Purpose: turn ECMWF 100 m wind components at a dozen points into one number per time, the fleet's
mean wind speed, using the information that existed at each cycle and nothing later: of all rows
for a valid time, the one issued last at or before the cutoff counts (a newer run replaces an
older one only after its upload time).
Inputs: forecast rows `ecmwf_u100` and `ecmwf_v100` (entity = point, valid time `ts_start_utc`,
`issued_at_utc` = upload time) and the capacity shares of the points from `config/ecmwf.yaml`.
Outputs: `fleet_speed_table` (valid time, issue time, fleet speed) and `Timeline`, a sweep over
cycles in time order that returns the speed at any time between the 3-hourly valid times by linear
interpolation; times without both neighbouring valid times available are missing (NaN).
Explained in: openspec/changes/m6-demo-prototype/explainer.md and docs/engine.md (section 8),
design D1-D2 and D5.
"""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np
import polars as pl

STEP_S = 10_800  # spacing of valid times in the open data (3 h)


def fleet_speed_table(
    u100: pl.DataFrame, v100: pl.DataFrame, shares: Mapping[str, float]
) -> pl.DataFrame:
    """Capacity-weighted mean wind speed per (valid time, issue time); complete groups only.

    A group is complete when every point with a positive share is present in both components.
    Speeds are computed per point first (the mean of speeds, not the speed of the mean).
    """
    weights = {point: share for point, share in shares.items() if share > 0}
    if not weights:
        raise ValueError("no point has a positive capacity share")
    total = sum(weights.values())
    joined = u100.select(
        "entity_id", "ts_start_utc", "issued_at_utc", pl.col("value").alias("u")
    ).join(
        v100.select("entity_id", "ts_start_utc", "issued_at_utc", pl.col("value").alias("v")),
        on=["entity_id", "ts_start_utc", "issued_at_utc"],
        how="inner",
    )
    joined = joined.filter(pl.col("entity_id").is_in(list(weights)))
    joined = joined.with_columns(
        ((pl.col("u") ** 2 + pl.col("v") ** 2).sqrt()).alias("speed"),
        pl.col("entity_id").replace_strict(weights, return_dtype=pl.Float64).alias("weight"),
    )
    grouped = (
        joined.group_by("ts_start_utc", "issued_at_utc")
        .agg(
            (pl.col("speed") * pl.col("weight")).sum().alias("weighted"),
            pl.col("entity_id").n_unique().alias("points"),
        )
        .filter(pl.col("points") == len(weights))
    )
    return grouped.select(
        pl.col("ts_start_utc").alias("valid_utc"),
        "issued_at_utc",
        (pl.col("weighted") / total).alias("speed"),
    ).sort("issued_at_utc", "valid_utc")


def to_epoch_s(values: pl.Series) -> np.ndarray:
    return values.dt.epoch("s").to_numpy().astype(np.int64)


class Timeline:
    """Sweep over cycles; `advance(cycle_s)` makes rows issued up to then current."""

    def __init__(self, table: pl.DataFrame) -> None:
        self._issued = to_epoch_s(table["issued_at_utc"])
        self._valid = to_epoch_s(table["valid_utc"])
        self._speed = table["speed"].to_numpy().astype(float)
        order = np.argsort(self._issued, kind="stable")
        self._issued, self._valid, self._speed = (
            self._issued[order],
            self._valid[order],
            self._speed[order],
        )
        if self._valid.size:
            if np.any(self._valid % STEP_S):
                raise ValueError("valid times must be multiples of 3 hours")
            self._first = int(self._valid.min() // STEP_S)
            size = int(self._valid.max() // STEP_S) - self._first + 2
        else:
            self._first, size = 0, 2
        self._current = np.full(size, np.nan)
        self._next = 0
        self._cycle: int | None = None

    def advance(self, cycle_s: int) -> None:
        if self._cycle is not None and cycle_s < self._cycle:
            raise ValueError("cycles must be visited in time order")
        self._cycle = cycle_s
        while self._next < self._issued.size and self._issued[self._next] <= cycle_s:
            self._current[self._valid[self._next] // STEP_S - self._first] = self._speed[self._next]
            self._next += 1

    def speed_at(self, times_s: np.ndarray) -> np.ndarray:
        """Fleet speed at `times_s` from what is current; NaN outside or without both neighbours."""
        times = np.asarray(times_s, float)
        position = times / STEP_S - self._first
        lower = np.floor(position).astype(int)
        fraction = position - lower
        inside = (lower >= 0) & (lower + 1 < self._current.size)
        lower = np.clip(lower, 0, self._current.size - 2)
        low, high = self._current[lower], self._current[lower + 1]
        speed = (1.0 - fraction) * low + fraction * high
        # exactly on a valid time only that value is needed
        speed = np.where(fraction == 0.0, low, speed)
        return np.where(inside, speed, np.nan)


def sweep_background(
    table: pl.DataFrame,
    cycles_s: np.ndarray,
    lead_offsets_s: np.ndarray,
    obs_times_s: np.ndarray,
    obs_cycle: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Background speed for every cycle and lead, and for every observation at its cycle.

    `bg_future[i, j]` is the speed at `cycles_s[i] + lead_offsets_s[j]` as known at cycle `i`;
    `bg_obs[k]` is the speed at `obs_times_s[k]` as known at cycle `obs_cycle[k]` (the first cycle
    at which the observation is available), which is what the filter sees when it processes it.
    """
    timeline = Timeline(table)
    bg_future = np.full((cycles_s.size, lead_offsets_s.size), np.nan)
    bg_obs = np.full(obs_times_s.size, np.nan)
    order = np.argsort(obs_cycle, kind="stable")
    pointer = 0
    for i, cycle in enumerate(cycles_s):
        timeline.advance(int(cycle))
        bg_future[i] = timeline.speed_at(cycle + lead_offsets_s)
        while pointer < order.size and obs_cycle[order[pointer]] <= i:
            k = order[pointer]
            if obs_cycle[k] == i:
                bg_obs[k] = float(timeline.speed_at(np.array([obs_times_s[k]]))[0])
            pointer += 1
    return bg_future, bg_obs
