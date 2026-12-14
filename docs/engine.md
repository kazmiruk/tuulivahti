# Engine reference

## 1. Grid and layers

Regular grid, default 10 × 10 km over lon 10–35°E, lat 57–71°N. Layers: S (10 m), H (hub height, output only), L (1000–850 hPa), M (850–600 hPa).

## 2. Superobservations

For cell c and layer ℓ with vectors i = 1..n:

- ū = (1/n) Σ uᵢ, v̄ = (1/n) Σ vᵢ (components, never angles)
- spread s² = (1/n) Σ [(uᵢ − ū)² + (vᵢ − v̄)²]
- observation error σ²_c = σ²_type / n_eff + s²/n, with n_eff capped (default 5) to avoid overconfidence from correlated vectors.

![Superobservation](images/superobs-components.svg)

*Averaging the components gives 4.6 m/s from 358°; averaging the angles gives 5.0 m/s from 180°, the wrong direction (synthetic vectors).*

## 3. Residual analysis (optimal interpolation)

Residual at observation k: y_k = obs_k − bg(x_k), per component.

For each grid point g, using observations within 3L:

- r_a(g) = b_gᵀ (B + R)⁻¹ y
- σ²_a(g) = σ²_b − b_gᵀ (B + R)⁻¹ b_g

where B_kj = σ²_b · ρ(x_k, x_j), b_g,k = σ²_b · ρ(g, x_k), R = diag(σ²_k).

Kernel (anisotropic Gaussian, along/across the background flow):

ρ(x, x') = exp(−d_∥² / 2L² − d_⊥² / 2(aL)²), default L = 75 km, a = 0.6.

Analysed wind: u_a = u_bg + r_a. Far from observations r_a → 0 and σ²_a → σ²_b, so the analysis falls back to the background. This is what prevents cloudy-area winds from being extrapolated into clear-sky anticyclones, and what makes inverse-distance weighting unnecessary.

![Anticyclone comparison](images/anticyclone-comparison.svg)

*Synthetic test: averaging observed vectors exports edge winds into the clear centre (error 9.9 m/s); correcting the model keeps the centre at background quality (3.7 vs 3.8 m/s) and improves where clouds are.*

![Weights vs distance](images/weights-vs-distance.svg)

*Why a background term matters: with normalised 1/d² a lone observation 300 km away still takes full weight; with OI its influence vanishes beyond ~2L.*

![Superposition over Finland](images/superposition-over-finland.svg)

*Analysis = background + increment: the increment (panel 3) is large only near the observations, so the clear east keeps the model wind (synthetic truth with a weak-wind zone).*

## 4. Propagation between cycles (Kalman forecast step)

r_b(t + Δt, x) = e^(−Δt/τ) · r_a(t, x − u_bg Δt)  (semi-Lagrangian advection, default τ = 90 min)

σ²_b(t + Δt) = e^(−2Δt/τ) σ²_a + (1 − e^(−2Δt/τ)) σ²_clim

Update step = section 3 with r_b as prior instead of zero. Own vectors (every 10 min, larger σ) and AMVs (every 30 min, smaller σ) enter the same update; AMVs correct drift.

![Kalman example](images/kalman-example.svg)

*One cell: an own vector pulls the correction to 1.5 m/s, an AMV to 1.83 m/s and halves the uncertainty, 90 minutes of silence decay it to 0.67 m/s.*

## 5. Own optical flow

- Preprocess: IR 10.5 µm brightness temperature (all hours), VIS 0.8 µm reflectance (daylight); contrast normalisation; land/sea and clear-sky masks.
- Flow: TV-L1 or Farnebäck between images separated by the window W (20 or 30 min, V5e); updated every 10 min. The figure below shows the simplest version of the idea, block matching: find the shift that best matches each block between two frames.

![Block matching on two satellite frames](images/flow-block-matching.svg)

*Block matching on two frames 20 min apart recovers the known motion; flat clear-sky blocks (×) are rejected instead of getting a random vector (synthetic scene).*
- Confidence: local texture (gradient energy), forward–backward error, consistency with the previous flow field; threshold configurable.
- Height: match cloud-top brightness temperature to the ECMWF temperature profile at the location; record method; optional low-cloud restriction (cloud-top temperature within a set margin of 2 m temperature).
- Calibration (every 30 min): regress own speed on AMV speed for co-located pairs (same cell, layer, ±15 min) → bias, slope, direction bias, σ(confidence).

![Optical flow window](images/optical-flow-window.svg)

*Over Finland a 10-minute pair shifts clouds by about one pixel; 20–30-minute windows give a measurable shift before clouds change shape.*

## 6. Stage A — hub-height profile

Physics form: U_H = U_ref · (z_H / z_ref)^α, with α = f(stability proxies), fitted on soundings; z_ref = 10 m (station analysis) and a second anchor from layer L when available. Then gradient boosting on residuals with inputs: analysed S and L winds, ECMWF 100 m wind, 2 m temperature and trend, gust factor, cloud cover, hour, season, analysis variance.

![Wind profile](images/wind-profile.svg)

*4 m/s at 10 m means 5.8 m/s at 150 m in mixed air but 11.8 m/s on a stable night.*

![Wind vectors at 10 m and hub height](images/wind-vectors-hub-height.svg)

*Arrows point where the air moves; at 150 m they are about 1.5× longer (power law, α = 0.14, illustrative synthetic field).*

## 7. Stage B — power

P_national = Σ_clusters C_k(t) · f(U_H,k, direction, season), with C_k from the registry snapshot valid at t, outages from UMM versions published before the cycle, curtailment features (negative day-ahead price). Learned on Fingrid 75; ERA5 pretraining allowed.

![Power curve](images/power-curve.svg)

*Wind errors matter between cut-in and rated speed, where 1% of wind is about 3% of power; above rated they cost nothing.*

## 8. Nowcast

Target Δ(t+h) = actual − FG-RT(latest before cycle), h = 10 min … 4 h. Ladder: persistence → kinematic → quantile boosting → neural (gated). Outputs P10/P50/P90.

![Nowcast deviation](images/nowcast-deviation.svg)

*What the nowcast delivers: expected deviation from Fingrid's latest forecast with P10–P90 (illustrative data).*

## 9. Early warning

- Ramp: |ΔP| ≥ 10% of capacity within 60 min; probability, direction, expected arrival.
- Forecast break: expected |Δ| ≥ 5% of capacity within 2 h.
- Imbalance direction: Fingrid 369 per 15 min, 15–120 min ahead.
- Price spike: |P_imb − P_da| above the 95th percentile of the last 90 days.

## 10. Horizon combination (M7)

Per lead *L* (15 min … 6 h), one national production forecast **TV-BLEND** is

\[
\hat P_L = \mathrm{clip}\bigl(P_{\mathrm{pers}} + \sum_i w_{L,i}\,(F_{L,i} - P_{\mathrm{pers}}),\ 0,\ C\bigr)
\]

where \(P_{\mathrm{pers}}\) is persistence (last measured production available at the cycle),
\(F_{L,i}\) are the open forecasts at the same target (TV-KF median, background through the
fleet curve, FG-DA), and \(C\) is the capacity basis. Weights \(w_{L,i}\) are ridge least squares
on the previous six calendar months, fitted only on targets published before each month
(target end + 22 min observation lag), with no intercept (persistence is the anchor). Defaults:
`config/blend.yaml` (`ridge`, `train_months`, `leads_min`, `criterion_spread_eur_per_mwh` for euros).
Implementation: `engine/blend.py`, jobs `vahti blend` / `vahti blend --replay`, evaluation
`vahti blend --evaluate` (replay rows only) and `vahti blend --evaluate-live` (live rows only,
`reports/blend_live_evaluation.md`, `data/nowcast/blend/live_evaluation.parquet`). Store key
`nowcast_blend`. Success criterion and recommendation per lead: `engine/source_eval.py`,
`docs/verification.md` V21–V24.
