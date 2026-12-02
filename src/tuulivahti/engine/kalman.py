"""One-state Kalman filter on the wind correction r = effective wind minus background wind.

Purpose: the weather model's wind is wrong in a way that persists for hours (a front arrives
late, a ridge is stronger). The filter keeps one number, the correction r in m/s for the fleet,
learns it from the production that has been measured, lets it fade with a time constant tau, and
widens its uncertainty as it fades back to what the model alone knows.
Inputs: `KalmanParams` (tau, climatological spread, observation noise), observations
`z = effective wind - background wind` with their variance, at known times.
Outputs: the state (r, variance) at the time of the last observation and, for any later target
time, the forecast correction and its variance:
    r(t+dt)   = exp(-dt/tau) * r(t)
    var(t+dt) = exp(-2 dt/tau) * var(t) + (1 - exp(-2 dt/tau)) * sigma_clim^2
The update is the scalar Kalman update. The state is kept at the last observation time; forecasts
are made from there, so silent periods (no usable observation) decay correctly.
Explained in: docs/engine.md (section 4) and openspec/changes/m6-demo-prototype/design.md (D4).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class KalmanParams:
    tau_s: float  # decay time of the correction, seconds
    sigma_clim: float  # spread of the correction without information, m/s
    sigma_obs: float  # noise floor of one observation in wind units, m/s

    def __post_init__(self) -> None:
        if self.tau_s <= 0 or self.sigma_clim <= 0 or self.sigma_obs <= 0:
            raise ValueError("tau, sigma_clim and sigma_obs must be positive")


@dataclass
class KalmanState:
    """Correction and its variance at `time_s` (seconds on any consistent clock)."""

    r: float
    var: float
    time_s: float | None = None  # None until the first observation


def initial_state(params: KalmanParams) -> KalmanState:
    return KalmanState(0.0, params.sigma_clim**2, None)


def decay(params: KalmanParams, dt_s: np.ndarray | float) -> np.ndarray:
    return np.exp(-np.maximum(np.asarray(dt_s, float), 0.0) / params.tau_s)


def forecast(
    params: KalmanParams, state: KalmanState, time_s: np.ndarray | float
) -> tuple[np.ndarray, np.ndarray]:
    """Correction and variance at `time_s` (array or scalar) from the state's own time."""
    time_s = np.asarray(time_s, float)
    if state.time_s is None:
        return np.zeros_like(time_s), np.full_like(time_s, params.sigma_clim**2)
    factor = decay(params, time_s - state.time_s)
    r = factor * state.r
    var = factor**2 * state.var + (1.0 - factor**2) * params.sigma_clim**2
    return r, var


def update(
    params: KalmanParams, state: KalmanState, time_s: float, z: float, obs_var: float
) -> KalmanState:
    """Move the state to `time_s` and fold in the observation `z` with variance `obs_var`."""
    r_prior, var_prior = forecast(params, state, time_s)
    r_prior, var_prior = float(r_prior), float(var_prior)
    gain = var_prior / (var_prior + obs_var)
    return KalmanState(r_prior + gain * (z - r_prior), (1.0 - gain) * var_prior, time_s)
