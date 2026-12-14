"""Tests for the fleet power curve and the one-state Kalman filter (M6 tasks 3.2-3.4, 4.1).

All data are synthetic. Spec: openspec/changes/m6-demo-prototype/specs/hub-wind-nowcast/spec.md.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from tuulivahti.engine.curve import CurveError, PowerCurve, pool_adjacent_violators
from tuulivahti.engine.kalman import (
    KalmanParams,
    KalmanState,
    forecast,
    initial_state,
    update,
)


def true_share(wind: np.ndarray) -> np.ndarray:
    """A smooth fleet curve: cut-in near 3 m/s, plateau 0.85 above about 14 m/s."""
    return 0.85 / (1.0 + np.exp(-(wind - 8.5) / 1.6))


@pytest.fixture
def sample():
    rng = np.random.default_rng(1)
    wind = rng.uniform(0.0, 20.0, 20_000)
    share = np.clip(true_share(wind) + rng.normal(0, 0.03, wind.size), 0, 1)
    return wind, share


# ------------------------------------------------------------------ curve


def test_power_curve__pool_adjacent_violators_pools_decreasing_pairs():
    fitted = pool_adjacent_violators(np.array([1.0, 3.0, 2.0, 4.0]), np.array([1.0, 1.0, 1.0, 1.0]))
    assert fitted.tolist() == [1.0, 2.5, 2.5, 4.0]
    weighted = pool_adjacent_violators(np.array([3.0, 1.0]), np.array([3.0, 1.0]))
    assert weighted.tolist() == [2.5, 2.5]


def test_power_curve__curve_recovery_is_monotone_and_close(sample):
    wind, share = sample
    curve = PowerCurve.fit(wind, share)
    assert np.all(np.diff(curve.share) >= 0)
    grid = np.linspace(2.0, 18.0, 33)
    assert np.max(np.abs(curve.power(grid) - true_share(grid))) < 0.03
    assert curve.plateau == pytest.approx(0.85, abs=0.03)


def test_power_curve__tail_from_a_longer_window_lifts_the_plateau_and_keeps_the_rest(sample):
    wind, share = sample
    short = PowerCurve.fit(wind[wind < 9.0], share[wind < 9.0], min_samples=500)
    long = PowerCurve.fit(wind, share, min_samples=500)
    joined = short.with_tail(long)
    assert short.plateau < 0.6 and joined.plateau == pytest.approx(long.plateau)
    below = short.wind
    assert np.allclose(joined.power(below), short.power(below))
    assert np.all(np.diff(joined.share) >= 0) and np.all(np.diff(joined.wind) > 0)
    assert joined.power(15.0) == pytest.approx(long.power(15.0), abs=0.02)


def test_power_curve__inversion_returns_the_wind_in_the_steep_range(sample):
    wind, share = sample
    curve = PowerCurve.fit(wind, share)
    for w in (6.0, 8.0, 10.0, 12.0):
        assert float(curve.invert(curve.power(w))) == pytest.approx(w, abs=0.05)
    inside = curve.invertible(np.array([0.02, 0.2, 0.5, 0.8, 0.85]), low=0.10, high=0.85)
    assert inside.tolist() == [False, True, True, False, False]  # 0.8 > 0.85 * 0.85 plateau


def test_power_curve__slope_is_small_on_the_plateau_and_large_in_the_middle(sample):
    wind, share = sample
    curve = PowerCurve.fit(wind, share)
    assert float(curve.slope(8.5)) > 0.08
    assert float(curve.slope(18.0)) < 0.01


def test_power_curve__too_few_or_unspread_samples_are_refused():
    with pytest.raises(CurveError, match="at least"):
        PowerCurve.fit(np.ones(10), np.ones(10))
    with pytest.raises(CurveError, match="spread"):
        PowerCurve.fit(np.full(1000, 5.0), np.full(1000, 0.3))


def test_power_curve__nan_samples_are_ignored(sample):
    wind, share = sample
    share = share.copy()
    share[:100] = np.nan
    assert PowerCurve.fit(wind, share).samples == wind.size - 100


# ------------------------------------------------------------------ Kalman filter

PARAMS = KalmanParams(tau_s=5400.0, sigma_clim=2.0, sigma_obs=1.0)


def test_nowcast_filter__without_observation_the_forecast_is_the_background():
    state = initial_state(PARAMS)
    r, var = forecast(PARAMS, state, np.array([0.0, 3600.0]))
    assert r.tolist() == [0.0, 0.0] and var.tolist() == [4.0, 4.0]


def test_nowcast_filter__update_matches_the_hand_calculation():
    state = KalmanState(0.0, 1.0, 0.0)
    after = update(PARAMS, state, 0.0, z=2.0, obs_var=1.0)  # gain 1/2
    assert after.r == pytest.approx(1.0) and after.var == pytest.approx(0.5)
    r, var = forecast(PARAMS, after, 5400.0)  # one tau later
    e = math.exp(-1.0)
    assert float(r) == pytest.approx(e * 1.0)
    assert float(var) == pytest.approx(e**2 * 0.5 + (1 - e**2) * 4.0)


def test_nowcast_filter__correction_decays_and_uncertainty_returns_to_climatology():
    state = update(PARAMS, initial_state(PARAMS), 0.0, z=3.0, obs_var=0.25)
    r, var = forecast(PARAMS, state, np.array([0.0, 5400.0, 86400.0]))
    assert r[0] > r[1] > r[2] >= 0 and r[2] < 1e-6
    assert var[0] < var[1] < var[2] and var[2] == pytest.approx(4.0, abs=1e-6)


def test_nowcast_filter__synthetic_decaying_correction_beats_the_background():
    """The correction is an AR(1) process with the filter's own tau; observed with noise."""
    rng = np.random.default_rng(2)
    step = 900.0
    keep = math.exp(-step / PARAMS.tau_s)
    drive = PARAMS.sigma_clim * math.sqrt(1 - keep**2)  # keeps the stationary spread at sigma_clim
    true = np.zeros(2000)
    for k in range(1, true.size):
        true[k] = keep * true[k - 1] + rng.normal(0, drive)
    state = initial_state(PARAMS)
    leads = {1: ([], []), 4: ([], [])}  # 15 minutes and one hour ahead: (filtered, plain) errors
    for k in range(true.size - 4):
        state = update(PARAMS, state, step * k, true[k] + rng.normal(0, 0.5), 0.25)
        for lead, (filtered, plain) in leads.items():
            predicted, _ = forecast(PARAMS, state, step * (k + lead))
            filtered.append(float(predicted) - true[k + lead])
            plain.append(true[k + lead])  # the background alone predicts a correction of zero

    def rms(errors: list[float]) -> float:
        return float(np.sqrt(np.mean(np.square(errors))))

    # Theory without observation noise: the error is sqrt(1 - exp(-2 lead / tau)) of the spread,
    # 0.53 at 15 minutes and 0.86 at one hour; the noise of 0.5 m/s raises both a little.
    assert rms(leads[1][0]) < 0.7 * rms(leads[1][1])
    assert rms(leads[4][0]) < 0.97 * rms(leads[4][1])
    assert state.var < PARAMS.sigma_clim**2  # the observations made the state certain


def test_nowcast_filter__skipped_observations_decay_from_the_last_update():
    state = update(PARAMS, initial_state(PARAMS), 0.0, z=2.0, obs_var=0.25)
    direct, _ = forecast(PARAMS, state, 7200.0)
    # No observation between 0 and 7200 s: the same state is used, the decay is from time 0.
    assert float(direct) == pytest.approx(state.r * math.exp(-7200.0 / PARAMS.tau_s))


def test_nowcast_filter__parameters_must_be_positive():
    with pytest.raises(ValueError):
        KalmanParams(tau_s=0.0, sigma_clim=1.0, sigma_obs=1.0)
