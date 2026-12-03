# Tasks: M7 — Horizon models

## 0. Verification spikes
- [x] 0.1 V20: blend of persistence, TV-KF, background curve and FG-DA against the best open forecast per lead, rolling origin, hold-out apart, leave-one-out (done 2026-12-03: gain +4.5 % at 15 min to +26.1 % at 2 h and +6.5 % at 6 h; `spikes/v20_horizon_blend.py`, `docs/verification.md`)
- [x] 0.2 V20 addendum: training windows of 3, 6 and 12 months, a ridge of 0.0001 and 0.01, and a week-block bootstrap on the same test months; the window and the ridge chosen on the months before the hold-out, the hold-out read last; result and choice recorded in `docs/verification.md` (done 2026-12-03: 6 months and ridge 1e-3 kept by the rule; hold-out favours 12 months, not switched; see the V20 addendum and `spikes/v20b_window_ridge.py`)

## 1. Combination engine
- [x] 1.1 `config/blend.yaml` and its default copy with horizons and leads, training window, minimum rows, ridge, input list and the hold-out months, validated by a pydantic model (verify: `BlendConfig` in `config.py`; `test_blend_config__rejects_repeated_inputs_and_empty_leads`; the defaults file is listed in `DEFAULT_FILES`, `tests/test_init.py` counts 13)
- [x] 1.2 Fit and predict per lead around persistence, ridge least squares, limited to 0..capacity, weights returned with the fit window (verify: `tests/test_horizon_blend.py`: `..._identical_inputs_give_persistence`, `..._output_limits`, `..._weights_recover_the_known_combination`, `..._weights_per_lead`, `..._lead_without_enough_rows_is_unavailable`, `..._window_is_rolling_over_train_months`, `..._missing_input_gives_no_value_not_zero`, `..._unknown_input_is_rejected`)
- [x] 1.3 Replay job: `vahti blend --replay` (`engine/blend_job.py`) fits month by month on earlier months and writes `data/nowcast/blend/forecasts.parquet` (`blend_mw`, `fit_month`) and `fits.parquet` (weights, rows, reason when unavailable). The run on the local store (207 fits, 198 available) reproduces V20 over the 19 test months: all nine leads match to the megawatt (160, 191, 242, 280, 307, 345, 367, 380, 389 MW; FG-DA 416). Verify: `tests/test_horizon_blend.py` `..._forecasts_of_a_month_use_only_earlier_weights` (leakage), `..._training_rows_are_published_before_the_month`, `..._changing_data_after_the_cutoff_does_not_move_weights_or_forecasts`, `..._replay_writes_scored_rows_and_weights`.
- [x] 1.4 Live cycle: `vahti blend` without `--replay` (`live_blend`) scores the newest issue month with weights fitted before that month and replaces only that month; a missing input gives no value (null), never zero. Not yet on the VM timer (run after `vahti nowcast`; the deploy is a separate step). Verify: `..._live_keeps_earlier_months_and_replaces_the_newest`, `..._missing_input_gives_no_value_not_zero`. The reduced-input fallback of design D3 is not built: the spec allows unavailable.

## 2. Evaluation and settlement
- [ ] 2.1 Evaluation module and CLI command (rolling origin, hold-out apart, identical intervals, best open forecast per lead, month win share, day bootstrap, leave-one-out) with the criterion and the recommendation per lead (verify: synthetic fixtures for `source-evaluation` scenarios, including an interval that includes zero and a lead where the open forecast is recommended; the command reproduces the V20 tables)
- [ ] 2.2 Settlement variant `fg-da+tv-blend` with series `nowcast_blend`, same intervals and spreads as the other variants (verify: hand-calculated case as for the persistence variant; `docs/benchmark.md` lists the variant)
- [ ] 2.3 Euro table next to `fg-da+persistence` and `fg-da+tv-kf` for the replay and the hold-out at spreads 0, 5 and 10 €/MWh and lead 60 min (verify: numbers in the explainer Results; the combination's euro result is stated even when it is worse than persistence at a lead)

## 3. Improvement phase (each item decided on the criterion; none changes a default without the explainer and the docs)
- [ ] 3.1 Extend the σ_y grid below 0.01 and re-fit TV-KF; compare TV-KF and the combination at all leads on the months before the hold-out, read the hold-out last (verify: a V-item row with the numbers; the config changes only if both TV-KF and the combination improve)
- [ ] 3.2 Short-horizon state: production level and trend as the filter state with the weather forecast as an external input; **ask the human before implementing, because it changes `hub-wind-nowcast`** (verify: a delta spec agreed first; the new forecast is added as an input of the combination and judged by the leave-one-out gain at 15–60 min)
- [ ] 3.3 Least-absolute-deviation fit and a bias term by season against the ridge fit (verify: the choice recorded in a V-item row, chosen on the months before the hold-out)
- [ ] 3.4 Further open inputs one at a time (ECMWF 10 m wind and 2 m temperature, day-ahead price level, AMV departure), each as an extra column of the combination (verify: leave-one-out gain per lead for each input in a V-item row; an input that adds under 0.5 points at every lead is dropped)
- [ ] 3.5 `wind_fcst_fg_rt` as a fourth input once three months of snapshots exist (about 2027-03-02), live evaluation only, labelled live (verify: the ablation row for it, or a note in the explainer that the history is too short)

## 4. API, UI and integration
- [ ] 4.1 API: per lead the error of each source, the weights, the recommendation and the replay or live label (verify: `tests/test_api.py` cases for the new endpoint, read-only, as-of parameter)
- [ ] 4.2 UI page "horizons": error by lead of each source and of the combination, weights by lead, ablation, recommendation, links to the limits page; the method page explains the combination (verify: UI tests as for the other pages; a browser check of the page against the stored replay)
- [ ] 4.3 Live evaluation over the days the VM and the laptop have collected since the combination went live, labelled live, separate from the replay (verify: the table in the explainer; no live row mixed into the replay table)
- [ ] 4.4 Docs: explainer Results with measured numbers and deviations, `docs/engine.md` section for the combination, `docs/benchmark.md` variant, `openspec validate m7-horizon-models --strict`, `ruff`, `pytest`, `tools/docs_check.py` (verify: all pass)

## Workflow follow-up
- Archive only with explicit human approval; publish `docs/explainers/07-m7-horizon-models.md` at archive.
