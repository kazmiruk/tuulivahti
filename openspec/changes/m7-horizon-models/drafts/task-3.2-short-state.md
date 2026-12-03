# DRAFT — task 3.2 (not agreed, not implemented)

Status: proposal for approval. It changes `hub-wind-nowcast` (M6 delta), so per AGENTS.md it is
not implemented until the human approves this text. Files under `drafts/` are not specs.

## Why

The wind-correction filter (TV-KF) has no state for production itself. At 15 and 60 minutes the
measured production is the best predictor, and the filter only adds its weather correction on top
of the background curve (V19: the filter is behind persistence at 15 min, 222 against 170 MW on
the test months). The combination (M7, V21) gets 4.4 % at 15 min and 15.4 % at 60 min over
persistence by weighting the forecasts, but the short leads are where a production-level state
should add most.

## Scope of the change

Leads up to 60 minutes only. Medium and long leads keep the wind-correction filter unchanged.

## Requirement (MODIFIED for `hub-wind-nowcast`, Forecast with uncertainty)

The system SHALL produce forecasts for leads up to 60 minutes from a state-space model of the
national measured production per unit of capacity, with a level and a trend. Between cycles the
level SHALL follow its trend with a decay time configured in `config/nowcast.yaml`, and each
measured interval available at the cycle time SHALL update the level. The background-curve
forecast for the target interval SHALL enter as an external input with a fitted weight, and the
model MUST NOT use any value available only after the cycle time.

### Scenarios

- **Level from measured production:** WHEN the newest measured interval at the cycle is 700 MW of
  a 1 000 MW capacity THEN the level at the cycle is 0.70 per unit and the 15-minute forecast is
  within the uncertainty of 700 MW plus the weighted background change.
- **Weather input missing:** WHEN the background-curve value for a target is missing THEN the
  forecast falls back to the level and trend alone, and the row is labelled without weather input
  (it is never read as zero).
- **Medium leads unchanged:** WHEN a lead above 60 minutes is requested THEN the forecast is the
  existing TV-KF forecast and its tests are unchanged.

## Verification before the spec is final

- A spike `spikes/v22_short_state.py` (not yet written): the leave-one-out gain of the short-state
  model in the combination at 15, 30 and 60 min, against the current combination, on the same
  intervals and the same protocol as V21; the model is chosen on the test months and the hold-out
  is read last.
- Accepted only if it improves the combination at a short lead by at least 1 % on the test months
  and its day interval excludes zero there; otherwise the spec change is dropped and the result is
  recorded in `docs/verification.md`.

## What the human must decide

1. Approve the requirement text above (leads up to 60 minutes, production level and trend, weather
   as external input).
2. Whether the spike V22 runs first (recommended: no spec change until V22 shows a gain).
3. Whether the euro result (combination behind persistence at 60 min, V21) should be a second
   criterion before any short-lead change.
