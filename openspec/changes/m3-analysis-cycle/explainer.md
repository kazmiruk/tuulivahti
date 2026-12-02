# Explainer: M3 — Analysis cycle and own optical flow

## Summary

M3 is the core of the engine. Every 10 minutes it takes the latest ECMWF forecast and corrects it with what is observed right now — EUMETSAT wind vectors every 30 minutes, our own vectors from images every 10 minutes, and station wind at 10 m — producing a wind field over Finland and upwind areas with an uncertainty for every cell. This is the "where are we now" estimate that the weather model, hours old by the time it arrives, cannot give.

## The problem

Between ECMWF runs the model background ages: at a 06:00 UTC cycle the freshest run may be from 18 UTC the day before (M1). Observations are fresh but scattered: vectors exist only where there are trackable clouds, stations only at points near the ground. We need a way to merge an old-but-complete field with fresh-but-patchy observations — without inventing wind where nothing is observed.

The naive approach — average nearby vectors — fails in ways that matter:

- **Clear-sky anticyclone.** Clouds often sit on the edge of a high-pressure system, with strong wind along a front; the centre is clear and calm. Averaging the surrounding vectors exports the edge wind into the calm centre.
- **Curved flow.** Two neighbouring vectors of 10 m/s at 90° to each other average to about 7 m/s, although the wind along the curved streamline is 10 m/s everywhere. Opposite vectors average to zero.
- **Normalised weights.** Inverse-distance weighting (1/d²) divides by the sum of weights, so if every vector is 300 km away, together they still get 100% of the say.

![Anticyclone comparison](/docs/images/anticyclone-comparison.svg)

*Synthetic anticyclone with clouds only on its western edge: averaging vectors fails in the clear centre (9.9 m/s error), correcting the model does not make it worse than the model itself (3.7 vs 3.8 m/s).*

## Key concepts

- **Background** — the ECMWF forecast interpolated to the current time.
- **Residual** — observation minus background at the observation's place and height. It is what the model got wrong.
- **Superobservation** — the average of all vectors in one grid cell and layer, by components u and v.
- **Optimal interpolation (OI)** — a weighted combination of residuals in which weights depend on distance and on how accurate each observation and the background are.
- **Kalman filter** — repeat two steps: *predict* (carry the last estimate forward in time, growing its uncertainty) and *update* (blend in new observations by their accuracy).
- **Optical flow** — motion estimated for every pixel between two images.
- **Brightness temperature** — temperature inferred from IR radiance; for an opaque cloud it is roughly its top temperature.

## How it works

```mermaid
flowchart LR
  IMG[FCI image t] --> OF[Own vectors<br/>window 20–30 min]
  OF --> SO[Superobs per cell, layer]
  AMV[AMVs every 30 min] --> SO
  ST[Stations 10 m] --> RES
  SO --> RES[Residuals vs background]
  BG[ECMWF background at t] --> RES
  PREV[Previous residual field] --> PRED[Predict: advect + decay]
  PRED --> UPD[Update: OI with weights 1/σ²]
  RES --> UPD
  UPD --> OUT[Analysed wind + variance]
```

1. **Grid and layers.** 10 × 10 km cells over lon 10–35°E, lat 57–71°N; layers S (10 m), L (1000–850 hPa), M (850–600 hPa).
2. **Superobs.** All vectors in a cell and layer are averaged by u and v (never by angle — 350° and 10° must average to 0°, not 180°). A large cloud that yields 200 vectors over 20 cells becomes 20 observations, not 200, so one cloud cannot dominate by count.
3. **Residuals, not wind.** We analyse what the model got wrong. The model already knows the anticyclone and the curvature; its errors are small and smooth, so averaging *errors* does not suffer from cancellation or curvature. Where nothing is observed, the correction fades to zero and the analysis equals the background.
4. **Distance weighting with a "too far" notion.** Correlation between residuals falls with distance as a Gaussian with length scale L = 75 km (to be tuned): 0.80 at 50 km, 0.14 at 150 km, 0.0003 at 300 km. Because the background enters the same calculation with its own weight, a lone vector 300 km away barely moves the estimate — unlike normalised 1/d² weighting. The kernel is stretched along the wind (correlations extend further downstream than across).

   ![Weights vs distance](/docs/images/weights-vs-distance.svg)

   *Share of one observation's correction applied at a given distance: only the background term gives a notion of "too far".*
5. **Kalman cycle — worked example (one cell, one component).**
   - Start: background residual 0 m/s, background error σ_b = 2 m/s.
   - 10:00 own vector says the background is 3 m/s too slow, σ = 2 m/s. Gain K = σ_b² / (σ_b² + σ²) = 4/8 = 0.5. New residual = 0 + 0.5 × 3 = **1.5 m/s**; variance = (1 − 0.5) × 4 = 2, σ ≈ 1.41.
   - 10:30 AMV says +2.0 m/s, σ = 1 m/s. K = 2 / (2 + 1) = 0.67. Residual = 1.5 + 0.67 × (2.0 − 1.5) = **1.83 m/s**; variance = 0.33 × 2 = 0.67, σ ≈ 0.82. The accurate AMV pulls the estimate and shrinks the uncertainty — this is what "AMVs correct drift" means.
   - No data for 90 minutes (τ = 90 min). The residual decays by e⁻¹: 1.83 → **0.67 m/s**; variance grows towards the climatological 4: e⁻² × 0.67 + (1 − e⁻²) × 4 ≈ 3.55, σ ≈ 1.88. The system admits it knows less.
   - Between updates the residual field is also *advected* with the background wind: a correction observed over Sweden moves towards Finland at the speed of the flow.

   ![Kalman example](/docs/images/kalman-example.svg)

   *The worked example as a time series: estimate and ±σ band for one cell.*
6. **Own optical flow.** At 10 m/s a cloud moves 6 km in 10 minutes. Over Finland an IR pixel is stretched to several kilometres (M2), so a 10-minute pair shows a shift of about one pixel — too noisy. A 20-minute window gives ~12 km, a 30-minute window ~18 km, at the cost of clouds changing shape. We compute flow over a 20–30-minute window but update every 10 minutes (V5e chooses).

   ![Optical flow window](/docs/images/optical-flow-window.svg)

   *Shift in pixels for different winds and windows; below ~1.5 pixels noise dominates, beyond ~30 minutes clouds change too much.*
   - **Confidence:** a flat cloud deck has no texture, so its "motion" is invented by the algorithm's smoothing. We keep only cells with texture and with forward–backward agreement.
   - **Height:** a cloud top at 265 K is placed where the ECMWF temperature profile reaches 265 K — say 850 hPa, layer L. Inversions can make this ambiguous, so v1 may keep only low, warm cloud tops.
   - **Calibration:** every 30 minutes our vectors are compared with co-located AMVs. If ours are systematically 15% slow, we correct by 1/0.85 and set their σ from the scatter. If calibration drifts for three hours, their σ is inflated until it recovers.
7. **Surface layer.** Station 10 m winds enter as residuals in layer S with station-specific σ; they anchor the bottom of the profile that M4 uses for hub height.
8. **Degraded modes.** Missing AMVs, missing images, a stale background or stale actuals do not stop the cycle; variance is inflated and outputs carry flags.
9. **Timing.** Each cycle starts when an image is available and must store outputs within 5 minutes (p95). Every output carries `issued_at_utc`, so M5 can judge it as-of.

## Decisions and why

### Analyse residuals with a background term
- **Chosen:** OI on residuals with the background as prior.
- **Alternatives:** interpolate raw vectors; inverse-distance weighting.
- **Why they lose:** see the anticyclone, curvature and normalisation failures above.
- **What it costs us:** dependence on a reasonable background; when ECMWF is badly wrong *and* unobserved, we cannot fix it.

### Gaussian, flow-aligned kernel tuned by leave-one-out
- **Chosen:** Gaussian with L along flow and a shorter scale across.
- **Alternatives:** isotropic kernel; kriging with a fitted variogram per cycle.
- **Why they lose:** isotropic ignores that wind errors are elongated along the flow; per-cycle variograms are unstable with few points.
- **What it costs us:** two parameters to tune and re-check by season.

### OI-based Kalman filter instead of an ensemble filter
- **Chosen:** single-state Kalman with OI updates.
- **Alternatives:** ensemble Kalman filter.
- **Why they lose:** an ensemble needs many model runs we do not have and much more compute.
- **What it costs us:** simplified error covariances.

### Own vectors with a 20–30-minute window, calibrated to AMVs
- **Chosen:** classical dense flow (TV-L1 or Farnebäck), confidence mask, calibration every 30 minutes.
- **Alternatives:** learned optical flow; no own vectors.
- **Why they lose:** learned flow needs training data and GPUs; no own vectors means a 30-minute blind spot.
- **What it costs us:** noisier observations and height errors, contained by σ and calibration.

## How we know it works

- **Synthetic tests:** uniform flow; a rotating anticyclone with a clear-sky hole (centre must stay at the background value); a front passing through clusters.
- **Leave-one-out:** hide each AMV superob and predict it from the rest; plot error against distance to the nearest neighbour; report clear vs cloudy separately. If the residual approach works, the clear-sky penalty should be much smaller than for raw averaging.
- **Latency:** p95 ≤ 5 minutes over 24 hours.
- **Replay:** re-running a live day produces identical outputs.
- **What would prove it wrong:** leave-one-out errors no better than the background alone, or own vectors that never reduce error after calibration.

## Limits and risks

- Height assignment errors for own vectors → σ inflation, low-cloud restriction.
- Clear skies give no satellite information → analysis = background plus station corrections; reported as such.
- Parameter values (L, τ, σ) are starting points → tuned and recorded in design.md and here.

## What it enables next

- M4 converts the analysed S and L winds to hub height and production.
- M5 evaluates the engine's outputs as-of against Fingrid.

## Results

To be filled after implementation.

## Glossary

- **Advection** — transport of a field by the wind.
- **Gain (Kalman)** — how much a new observation moves the estimate; between 0 and 1.
- **Leave-one-out** — hide one observation, predict it from the others, repeat.
- **σ** — standard deviation of an error; weights are proportional to 1/σ².
- **τ** — decay time of corrections without new data.
