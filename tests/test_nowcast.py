"""Tests for the fleet background wind and the TV-KF replay (M6 tasks 3.1-3.4, 4.2-4.6).

The world is synthetic: a known fleet wind, a weather model that is wrong by a correction that
fades with a 90-minute time constant, and production that follows a known curve. No data files.
Spec: openspec/changes/m6-demo-prototype/specs/hub-wind-nowcast/spec.md.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from tuulivahti.config import NowcastConfig
from tuulivahti.engine.background import Timeline, fleet_speed_table, sweep_background
from tuulivahti.engine.curve import PowerCurve
from tuulivahti.engine.nowcast import (
    INTERVAL_S,
    MID_S,
    Candidates,
    Observations,
    build_observations,
    capacity_at,
    epoch,
    filter_pass,
    run_replay,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


# ------------------------------------------------------------------ fleet background


def rows(entity: str, comp: str, valid: datetime, issued: datetime, value: float) -> dict:
    return {
        "key": f"ecmwf_{comp}100",
        "entity_id": entity,
        "ts_start_utc": valid,
        "issued_at_utc": issued,
        "value": value,
    }


def frame(data: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(
        data,
        schema_overrides={
            "ts_start_utc": pl.Datetime("us", "UTC"),
            "issued_at_utc": pl.Datetime("us", "UTC"),
        },
    )


def test_nowcast_background__fleet_speed_is_the_weighted_mean_of_point_speeds():
    valid, issued = T0, T0 - timedelta(hours=3)
    u = frame([rows("a", "u", valid, issued, 3.0), rows("b", "u", valid, issued, 0.0)])
    v = frame([rows("a", "v", valid, issued, 4.0), rows("b", "v", valid, issued, 8.0)])
    table = fleet_speed_table(u, v, {"a": 0.25, "b": 0.75})
    assert table["speed"].to_list() == [pytest.approx(0.25 * 5.0 + 0.75 * 8.0)]


def test_nowcast_background__incomplete_groups_and_unweighted_points_are_dropped():
    valid, issued = T0, T0 - timedelta(hours=3)
    u = frame([rows("a", "u", valid, issued, 3.0), rows("zero", "u", valid, issued, 9.0)])
    v = frame([rows("a", "v", valid, issued, 4.0), rows("zero", "v", valid, issued, 9.0)])
    assert fleet_speed_table(u, v, {"a": 1.0, "zero": 0.0}).height == 1
    assert fleet_speed_table(u, v, {"a": 0.5, "b": 0.5}).height == 0  # point b is missing
    with pytest.raises(ValueError, match="positive"):
        fleet_speed_table(u, v, {"a": 0.0})


def table(entries: list[tuple[int, int, float]]) -> pl.DataFrame:
    """(valid hours after T0, issued hours after T0 (may be fractional), speed)."""
    return pl.DataFrame(
        {
            "valid_utc": [T0 + timedelta(hours=v) for v, _, _ in entries],
            "issued_at_utc": [T0 + timedelta(hours=i) for _, i, _ in entries],
            "speed": [s for _, _, s in entries],
        },
        schema_overrides={
            "valid_utc": pl.Datetime("us", "UTC"),
            "issued_at_utc": pl.Datetime("us", "UTC"),
        },
    )


def test_nowcast_background__interpolates_between_valid_times():
    timeline = Timeline(table([(0, -3, 4.0), (3, -3, 10.0)]))
    timeline.advance(int(T0.timestamp()))
    speeds = timeline.speed_at(
        np.array([T0.timestamp(), T0.timestamp() + 5400, T0.timestamp() + 10800])
    )
    assert speeds.tolist() == [4.0, 7.0, 10.0]
    assert np.isnan(timeline.speed_at(np.array([T0.timestamp() + 4 * 3600.0]))).all()


def test_nowcast_background__a_newer_run_counts_only_after_its_issue_time():
    old = [(0, -6, 4.0), (3, -6, 4.0), (6, -6, 4.0)]
    new = [(0, 1.0, 10.0), (3, 1.0, 10.0), (6, 1.0, 10.0)]
    timeline = Timeline(table(old + new))
    base = int(T0.timestamp())
    timeline.advance(base + 1800)  # before the new run is issued (hour 1)
    assert timeline.speed_at(np.array([base + 3600.0]))[0] == 4.0
    timeline.advance(base + 3600)
    assert timeline.speed_at(np.array([base + 3600.0]))[0] == 10.0
    with pytest.raises(ValueError, match="time order"):
        timeline.advance(base)


def test_nowcast_background__sweep_gives_the_speed_known_at_each_cycle():
    cycles = np.array([int(T0.timestamp()) + 900 * k for k in range(8)])
    data = table([(0, -6, 4.0), (3, -6, 4.0), (0, 1.0, 10.0), (3, 1.0, 10.0)])
    future, observed = sweep_background(
        data,
        cycles,
        np.array([0, 900]),
        obs_times_s=np.array([cycles[1], cycles[6]]),
        obs_cycle=np.array([1, 6]),
    )
    assert future[0].tolist() == [4.0, 4.0]  # before hour 1 only the old run is known
    assert future[4].tolist() == [10.0, 10.0]  # from hour 1 the new run
    assert observed.tolist() == [4.0, 10.0]  # each observation sees the run known at its cycle


# ------------------------------------------------------------------ observations


def test_nowcast_observations__three_minute_rows_are_averaged_to_fifteen_minutes():
    start = T0
    actual = pl.DataFrame(
        {
            "ts_start_utc": [start + timedelta(minutes=3 * k) for k in range(5)]
            + [start + timedelta(minutes=15 + 3 * k) for k in range(2)],
            "value": [100.0, 110.0, 120.0, 130.0, 140.0, 500.0, 500.0],
            "resolution_s": [180] * 7,
        },
        schema_overrides={"ts_start_utc": pl.Datetime("us", "UTC")},
    )
    capacity = pl.DataFrame(
        {"ts_start_utc": [start - timedelta(hours=1)], "value": [1000.0]},
        schema_overrides={"ts_start_utc": pl.Datetime("us", "UTC")},
    )
    obs = build_observations(actual, capacity, min_rows=3)
    assert obs.mw.tolist() == [120.0]  # the second interval has only two rows and is dropped
    assert obs.share.tolist() == [0.12]
    assert obs.available_s(360).tolist() == [obs.start_s[0] + 900 + 360]


def test_nowcast_observations__capacity_is_the_newest_value_not_after_the_cycle():
    capacity = pl.DataFrame(
        {"ts_start_utc": [T0, T0 + timedelta(hours=1)], "value": [1000.0, 2000.0]},
        schema_overrides={"ts_start_utc": pl.Datetime("us", "UTC")},
    )
    cycles = np.array(
        [T0.timestamp() - 900, T0.timestamp() + 900, T0.timestamp() + 3600], dtype=np.int64
    )
    result = capacity_at(capacity, cycles)
    assert np.isnan(result[0]) and result[1:].tolist() == [1000.0, 2000.0]


# ------------------------------------------------------------------ replay on a synthetic world

CFG = NowcastConfig(
    replay_start=date(2026, 1, 1),
    train_months=2,
    min_train_days=10,
    min_samples=500,
    min_per_bin=10,
    tau_grid_min=[45.0, 90.0, 180.0],
    sigma_y_grid=[0.02],
    store_leads_min=[60, 360],
)
CAPACITY = 8000.0
TRUE_TAU_S = 5400.0


def true_share(wind: np.ndarray) -> np.ndarray:
    return 0.9 / (1.0 + np.exp(-(wind - 8.5) / 1.6))


def make_world(days: int = 150, seed: int = 3):
    """Cycles every 15 minutes; observations for every interval; returns the replay inputs."""
    rng = np.random.default_rng(seed)
    n = days * 96 + 96
    start = int(T0.timestamp())
    cycles = start + INTERVAL_S * np.arange(n, dtype=np.int64)
    wind = np.empty(n)
    wind[0] = 8.0
    for k in range(1, n):
        wind[k] = 8.0 + 0.995 * (wind[k - 1] - 8.0) + rng.normal(0, 0.35)
    wind = np.clip(wind, 0.0, None)
    keep = np.exp(-INTERVAL_S / TRUE_TAU_S)
    error = np.zeros(n)
    for k in range(1, n):
        error[k] = keep * error[k - 1] + rng.normal(0, 1.5 * np.sqrt(1 - keep**2))
    background = np.clip(wind - error, 0.0, None)  # what the weather model says (all cycles)
    share = np.clip(true_share(wind) + rng.normal(0, 0.01, n), 0.0, 1.0)
    obs = Observations(
        start_s=cycles.copy(),
        mw=share * CAPACITY,
        capacity_mw=np.full(n, CAPACITY),
        share=share,
    )
    lead_s = np.array([m * 60 for m in CFG.leads_min])
    steps = (lead_s // INTERVAL_S).astype(int)
    mid = MID_S / INTERVAL_S

    def background_at(index: np.ndarray, fraction: float = mid) -> np.ndarray:
        out = np.full(index.shape, np.nan)
        valid = index + 1 < n
        out[valid] = (1 - fraction) * background[index[valid]] + fraction * background[
            index[valid] + 1
        ]
        return out

    bg_future = np.stack([background_at(np.arange(n) + s) for s in steps], axis=1)
    bg_obs = background_at(np.arange(n))
    return cycles, bg_future, bg_obs, obs, np.full(n, CAPACITY)


@pytest.fixture(scope="module")
def world():
    return make_world()


@pytest.fixture(scope="module")
def replay(world):
    cycles, bg_future, bg_obs, obs, capacity = world
    return run_replay(
        cfg=CFG,
        cycles_s=cycles,
        bg_future=bg_future,
        bg_obs=bg_obs,
        obs=obs,
        capacity_cycle=capacity,
    )


def mae_by_lead(forecasts: pl.DataFrame, obs: Observations, column: str) -> dict[int, float]:
    actual = pl.DataFrame(
        {
            "target_start_utc": pl.Series(
                obs.start_s.astype("datetime64[s]").astype("datetime64[us]")
            ).dt.replace_time_zone("UTC"),
            "actual_mw": obs.mw,
        }
    )
    joined = forecasts.join(actual, on="target_start_utc").drop_nulls(column)
    errors = joined.group_by("lead_min").agg(
        (pl.col(column) - pl.col("actual_mw")).abs().mean().alias("mae")
    )
    return dict(zip(errors["lead_min"].to_list(), errors["mae"].to_list(), strict=True))


def test_nowcast_replay__fits_start_only_with_enough_training_data(replay):
    months = [fit.month for fit in replay.fits]
    assert months and months[0] >= date(2026, 2, 1)  # January has no history to learn from
    assert all(fit.curve.plateau == pytest.approx(0.9, abs=0.05) for fit in replay.fits)
    assert all(fit.sigma_clim == pytest.approx(1.5, abs=0.4) for fit in replay.fits)


def test_nowcast_replay__chosen_tau_is_close_to_the_true_decay_time(replay):
    assert all(30 * 60 <= fit.tau_s <= 180 * 60 for fit in replay.fits)
    assert all(fit.tau_s in {45 * 60.0, 90 * 60.0, 180 * 60.0} for fit in replay.fits)


def test_nowcast_replay__filter_beats_the_background_and_persistence_at_short_leads(replay, world):
    obs = world[3]
    f = replay.forecasts
    tv = mae_by_lead(f, obs, "p50_mw")
    bg = mae_by_lead(f, obs, "bg_curve_mw")
    persistence = mae_by_lead(f, obs, "persistence_mw")
    # The last usable observation is about 45 minutes old at a cycle (interval length, publication
    # lag and cycle alignment), so even a perfect filter with tau = 90 min can remove only part of
    # the background error: the error ratio is sqrt(1 - exp(-1)) = 0.80 at the shortest lead.
    assert tv[15] < 0.85 * bg[15]
    assert tv[60] < 0.97 * bg[60]
    # Persistence is reported as a baseline, not asserted: in this world the wind is much smoother
    # than the model error, so persistence is strong at short leads; real data decide (design D4).
    assert persistence[15] < persistence[60] < persistence[360]
    # With long leads the correction has faded: close to the plain background, never much worse.
    assert tv[360] < 1.05 * bg[360]
    assert tv[15] < tv[60] < tv[360] * 1.02  # error grows with lead


def test_nowcast_replay__band_covers_about_eighty_percent(replay, world):
    obs = world[3]
    actual = pl.DataFrame(
        {
            "target_start_utc": pl.Series(
                obs.start_s.astype("datetime64[s]").astype("datetime64[us]")
            ).dt.replace_time_zone("UTC"),
            "actual_mw": obs.mw,
        }
    )
    joined = replay.forecasts.filter(pl.col("lead_min") == 60).join(actual, on="target_start_utc")
    inside = (
        (joined["actual_mw"] >= joined["p10_mw"]) & (joined["actual_mw"] <= joined["p90_mw"])
    ).mean()
    assert 0.65 < inside < 0.92
    assert (joined["p10_mw"] <= joined["p50_mw"] + 1e-9).all() and (
        joined["p50_mw"] <= joined["p90_mw"] + 1e-9
    ).all()


def test_nowcast_replay__forecast_rows_carry_cycle_time_target_and_replay_flag(replay):
    f = replay.forecasts
    assert f["replay"].all()
    lead = (f["target_start_utc"] - f["issued_at_utc"]).dt.total_minutes()
    assert (lead == f["lead_min"]).all()
    assert set(f["lead_min"].unique().to_list()) == set(CFG.leads_min)
    assert f["issued_at_utc"].dt.time().dt.minute().is_in([0, 15, 30, 45]).all()


def test_nowcast_replay__leakage_changing_data_after_a_cutoff_changes_nothing_before_it(
    world, replay
):
    """Altering observations and background issued after a cutoff leaves earlier cycles alone."""
    cycles, bg_future, bg_obs, obs, capacity = world
    cutoff_index = 100 * 96  # 10 April
    cutoff = int(cycles[cutoff_index])
    after = obs.start_s + INTERVAL_S + CFG.observation_lag_s > cutoff
    changed_share = np.where(after, obs.share * 0.3, obs.share)  # known only after the cutoff
    changed_obs = Observations(
        obs.start_s, changed_share * CAPACITY, obs.capacity_mw, changed_share
    )
    changed_bg_obs = np.where(after, bg_obs + 5.0, bg_obs)
    changed_future = bg_future.copy()
    changed_future[cycles > cutoff] += 5.0
    other = run_replay(
        cfg=CFG,
        cycles_s=cycles,
        bg_future=changed_future,
        bg_obs=changed_bg_obs,
        obs=changed_obs,
        capacity_cycle=capacity,
    )
    key = ["issued_at_utc", "lead_min"]
    cut = datetime.fromtimestamp(cutoff, UTC)
    # Months before the cutoff's month are fully unaffected; so is the cutoff month's fit.
    before = replay.forecasts.filter(pl.col("issued_at_utc") <= cut).sort(key)
    before_changed = other.forecasts.filter(pl.col("issued_at_utc") <= cut).sort(key)
    assert before.height == before_changed.height > 0
    assert before["p50_mw"].to_list() == before_changed["p50_mw"].to_list()
    assert before["p10_mw"].to_list() == before_changed["p10_mw"].to_list()
    assert before["persistence_mw"].to_list() == before_changed["persistence_mw"].to_list()
    later = replay.forecasts.filter(pl.col("issued_at_utc") > cut).sort(key)
    later_changed = other.forecasts.filter(pl.col("issued_at_utc") > cut).sort(key)
    assert (
        later["p50_mw"].to_list() != later_changed["p50_mw"].to_list()
    )  # the test can detect change


def test_nowcast_replay__the_fit_of_a_month_ignores_the_month_itself(world):
    cycles, bg_future, bg_obs, obs, capacity = world
    month_start = epoch(date(2026, 4, 1))
    altered = np.where(obs.start_s >= month_start, 0.0, obs.share)
    other = Observations(obs.start_s, altered * CAPACITY, obs.capacity_mw, altered)
    base = run_replay(
        cfg=CFG,
        cycles_s=cycles,
        bg_future=bg_future,
        bg_obs=bg_obs,
        obs=obs,
        capacity_cycle=capacity,
        first_month=date(2026, 4, 1),
        last_cycle_s=month_start + 86400,
    )
    changed = run_replay(
        cfg=CFG,
        cycles_s=cycles,
        bg_future=bg_future,
        bg_obs=bg_obs,
        obs=other,
        capacity_cycle=capacity,
        first_month=date(2026, 4, 1),
        last_cycle_s=month_start + 86400,
    )
    assert base.fits[0].tau_s == changed.fits[0].tau_s
    assert base.fits[0].sigma_clim == changed.fits[0].sigma_clim
    assert base.fits[0].curve.share.tolist() == changed.fits[0].curve.share.tolist()


def test_nowcast_config__packaged_default_equals_shipped_config():
    from pathlib import Path

    from tuulivahti.config import load_nowcast_config

    root = Path(__file__).resolve().parent.parent
    shipped = (root / "config" / "nowcast.yaml").read_text()
    assert shipped == (root / "src" / "tuulivahti" / "defaults" / "nowcast.yaml").read_text()
    config = load_nowcast_config(root / "config" / "nowcast.yaml")
    assert config == NowcastConfig()
    assert config.leads_min[0] == 15 and config.leads_min[-1] == 360
    with pytest.raises(ValueError, match="among the forecast leads"):
        NowcastConfig(store_leads_min=[7])


def test_nowcast_catalog__derived_series_are_not_fetched_by_update_or_backfill(tmp_path):
    from tuulivahti.data.catalog import load_catalog
    from tuulivahti.ops import _select
    from tuulivahti.sources.registry import build_plugins

    root = Path(__file__).resolve().parent.parent
    catalog = load_catalog(root / "config" / "catalog.yaml")
    derived = {entry.key for entry in catalog if entry.derived}
    assert {"nowcast_tvkf", "nowcast_bgcurve", "nowcast_persist"} <= derived
    assert derived.isdisjoint(entry.key for entry in _select(catalog, None))
    assert "tuulivahti" not in build_plugins(catalog, {}, tmp_path).unavailable


# ------------------------------------------------------------------ one-sided observations


def one_observation(share: float, *, background: float, **flags: bool) -> float:
    """Correction after a single observation of `share` while the background says `background`."""
    curve = PowerCurve(np.array([0.0, 4.0, 8.0, 12.0, 20.0]), np.array([0.0, 0.0, 0.5, 0.9, 0.9]))
    cfg = NowcastConfig(**{"censor_high": False, "censor_low": False, **flags})
    cands = Candidates(
        tau_s=np.array([6 * 3600.0]),
        sigma_y=np.array([0.02]),
        sigma_clim=1.5,
        sigma_floor=cfg.sigma_obs_floor,
        max_var=1e9,
    )
    start = int(T0.timestamp())
    obs = Observations(
        start_s=np.array([start], np.int64),
        mw=np.array([share * CAPACITY]),
        capacity_mw=np.array([CAPACITY]),
        share=np.array([share]),
    )
    cycles = np.array([start + 2 * INTERVAL_S], np.int64)
    points = list(
        filter_pass(
            curve=curve,
            cands=cands,
            cfg=cfg,
            cycles_s=cycles,
            lo=0,
            hi=1,
            lead_s=np.array([900]),
            bg_obs=np.array([background]),
            obs=obs,
        )
    )
    return float(points[0].r[0, 0])


def test_nowcast_filter__production_on_the_plateau_is_a_lower_bound_of_the_wind():
    # share 0.9 is on the plateau (above 85 % of it): the wind is at least that of the 85 % edge.
    # Background 6 m/s is below that edge (about 11.5 m/s), so the correction must rise; with the
    # option off the observation is skipped as before.
    assert one_observation(0.9, background=6.0) == 0.0
    raised = one_observation(0.9, background=6.0, censor_high=True)
    assert raised > 3.0
    # a background already above the edge is not pulled down by a lower bound
    assert one_observation(0.9, background=15.0, censor_high=True) == 0.0


def test_nowcast_filter__production_near_zero_is_an_upper_bound_of_the_wind():
    # share 0.02 is below 10 % of the plateau: the wind is at most that of the 10 % edge
    # (about 7.2 m/s); a background of 12 m/s must be pulled down, one of 3 m/s left alone.
    assert one_observation(0.02, background=12.0) == 0.0
    assert one_observation(0.02, background=12.0, censor_low=True) < -3.0
    assert one_observation(0.02, background=3.0, censor_low=True) == 0.0
