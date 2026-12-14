# Delta for hub-wind-nowcast

## Purpose

Estimate the wind seen by the Finnish wind fleet at turbine height and turn it into an as-of-correct production forecast with uncertainty, by correcting a weather-model background with the wind implied by actual production.

## ADDED Requirements

### Requirement: Fleet background wind
The system SHALL compute a fleet background wind as the capacity-weighted mean of the ECMWF 100 m wind speed at the configured points, using only runs whose `issued_at_utc` is at or before the cutoff.

#### Scenario: Newest eligible run
- **WHEN** a cycle at 10:15 UTC needs the background for 12:00, the 00 UTC run was uploaded at 07:34 the same day and the 06 UTC run at 13:40
- **THEN** the background comes from the 00 UTC run, because the 06 UTC run did not exist yet at 10:15

### Requirement: Fleet power curve
The system SHALL fit a monotone fleet power curve (production per unit of `wind_capacity_fcst_basis` against the fleet background wind) using only training periods that end before the cutoff, and MUST store the fit window and parameters with every forecast it produces.

#### Scenario: No future data in the fit
- **WHEN** a cutoff is given
- **THEN** no row with a target interval after the cutoff influences the fitted curve

### Requirement: Effective wind from production
The system SHALL derive the effective wind of an interval by inverting the fleet curve at the observed production per unit of capacity, and MUST mark an interval as not invertible when the production lies outside the configured range (default 10–85 % of capacity).

#### Scenario: Near rated power
- **WHEN** production is at 92 % of capacity
- **THEN** the interval is marked not invertible and gives no effective wind

The system SHALL treat a not invertible interval as a one-sided observation unless disabled in `config/nowcast.yaml` (`censor_high`, `censor_low`): production on the plateau means the wind is at least that of the upper edge of the invertible range, production near zero that it is at most that of the lower edge, and the correction is moved to that edge only when the current estimate lies on the wrong side of it.

#### Scenario: Plateau production is a lower bound
- **WHEN** production is on the plateau and the background wind is below the wind at the upper edge of the invertible range
- **THEN** the correction rises so that the corrected wind equals that edge, and when the background is already above the edge the correction is unchanged

#### Scenario: One-sided observations disabled
- **WHEN** `censor_high` and `censor_low` are false and production lies outside the invertible range
- **THEN** the filter performs no update with it

### Requirement: Kalman correction
The system SHALL maintain a one-state filter on the difference between effective wind and background wind, propagate it with `r(t+Δt) = e^(−Δt/τ) r(t)` and the matching variance recursion of `docs/engine.md` section 4, and update it with each invertible observation available at the cycle time (`ts_end_utc + observation_lag` at or before the cutoff).

#### Scenario: Known decay
- **WHEN** synthetic data follow a first-order decaying correction with known τ and noise
- **THEN** the filter's estimate converges to the true correction within a tolerance set in the test, and the reported variance covers it in at least 90 % of steps

### Requirement: Forecast with uncertainty
Every 15 minutes the system SHALL produce P10, P50 and P90 production forecasts for leads from 15 minutes to 6 hours, mapping the corrected wind and its variance through the fleet curve, and SHALL store them with `issued_at_utc` equal to the cycle time and a flag marking replay rows.

#### Scenario: Stored with issue time
- **WHEN** a cycle runs
- **THEN** rows for all leads are stored with the cycle time as `issued_at_utc`, and a later query as of that time returns them while a query as of an earlier time does not

### Requirement: Baselines and honest comparison
The system SHALL evaluate TV-KF against the plain background curve (no correction), persistence of the latest observation and FG-DA on identical intervals, report error by lead as percent of capacity, and MUST label replay results as replay.

#### Scenario: Common sample
- **WHEN** one baseline has no forecast for an interval
- **THEN** the interval is excluded for all competitors and counted
