# Design: M3 — Analysis cycle

Detailed maths is in `docs/engine.md`. This document records decisions.

## Decisions

### D1. Analyse the residual, not the wind
- Analysed quantity: r = observation − background (per layer, u and v).
- Alternatives: interpolating raw vectors (fails in clear-sky regions: cloudy-area winds are extrapolated into anticyclones; averaging components on curved flow underestimates speed).
- Why: the background already contains synoptic structure; residuals are small and smooth, and far from observations they decay to zero so the analysis falls back to the background.

### D2. Optimal interpolation with a Gaussian, flow-anisotropic kernel
- Length scale L (default 75 km) along the flow, shorter across (default ratio 0.6); tuned by leave-one-out on AMVs.
- Alternatives: inverse-distance weighting (no notion of "too far" after normalisation, no uncertainty, overweights clusters of vectors); full ensemble Kalman filter (too heavy for v1).
- Observation weights ∝ 1/σ²; background term included so that distant observations lose influence in absolute terms.

### D3. Superobs per cell and layer
- Average u and v (never angles) of all vectors per 10 × 10 km cell and layer; keep count and spread; empty cells stay empty.
- Why: prevents a single large cloud from dominating by vector count; reduces correlated noise.

### D4. Temporal propagation
- Forecast step every 10 minutes: semi-Lagrangian advection of the residual field with the layer's background wind, then exponential decay toward zero with τ (default 90 minutes).
- AMV updates enter with low σ and correct drift from noisier own vectors.

### D5. Own optical flow
- Classical dense flow (TV-L1 or Farnebäck via OpenCV, or the Lucas–Kanade/VET implementations in pysteps, BSD-3) on preprocessed IR 10.5 µm (all hours) and VIS 0.8 µm (daylight).
- Displacement window 20–30 minutes, updated every 10 minutes (V5e decides).
- Confidence: texture, forward–backward consistency, temporal consistency; low-confidence cells dropped.
- Height: cloud-top brightness temperature matched to the ECMWF temperature profile; v1 may restrict to low clouds.
- Calibration every 30 minutes against co-located AMVs: speed bias, direction bias, σ as a function of confidence.

### D6. Degraded modes
- Missing AMVs, missing images, stale background (>12 h), stale actuals: continue with available inputs, inflate variance, set flags.

## Risks

- Height assignment errors for own vectors; mitigated by low-cloud restriction and calibration.
- Oblique viewing geometry and parallax over Finland; to be quantified in V5e.
