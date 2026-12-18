# Delta for imbalance-direction

## Purpose

Replay-only models that predict mFRR dominating direction and the sign of (imbalance price − day-ahead price) at leads of 15–120 minutes, with as-of features and honest probabilistic metrics.

## ADDED Requirements

### Requirement: Issue time and leads

For each 15-minute delivery interval **Q** and configured lead **L**, the system MUST issue predictions at **T** = `start(Q) − L` using only inputs available at or before **T** per the lag table (V27).

#### Scenario: Lead 60 minutes
- **WHEN** **Q** starts at 10:00 UTC and **L** is 60 minutes
- **THEN** the prediction row carries `issued_at_utc` = 09:00 UTC and `lead_min` = 60

#### Scenario: Future information excluded
- **WHEN** a store row has `issued_at_utc` after **T**
- **THEN** that row MUST NOT appear in features for that prediction

### Requirement: Replay-only evaluation rows

Training, metrics and model outputs used in reports MUST use rows with `quality_flag = replay` for any forecast-like series (including `nowcast_blend`). Live rows MUST NOT be mixed into replay evaluation tables.

#### Scenario: Blend feature
- **WHEN** the wind combination is read for a replay evaluation
- **THEN** only `nowcast_blend` rows with `quality_flag = replay` are joined

### Requirement: Hold-out integrity

The last two calendar months configured as hold-out MUST be excluded from threshold selection, hyperparameter choice, spread-bucket edges and feature selection. They MAY be scored with models fit only on earlier months.

#### Scenario: Threshold tuning
- **WHEN** a policy threshold is chosen
- **THEN** the hold-out months are not in the loss used to pick it

### Requirement: Baselines

The system MUST implement, in order: climatology by hour and month; persistence of the last published dominating direction; sign of the latest `calculated_imbalance` available at **T**.

#### Scenario: Persistence baseline
- **WHEN** the last published direction before **T** is +1
- **THEN** the persistence forecast for direction at **Q** is +1 unless V28 documents a different tie rule in config

### Requirement: Learned models

After baselines, the system MUST train multinomial logistic regression and a gradient-boosted classifier (HistGradientBoosting by default) on the same feature matrix with monthly rolling-origin refit.

#### Scenario: Monthly refit
- **WHEN** scoring month M
- **THEN** the model is fit only on months strictly before M whose targets were known before M per design D4

### Requirement: Metrics

For each lead and target, the system MUST report log loss, Brier score, accuracy against the base rate, calibration bins, and a 95 % confidence interval from day bootstrap resampling.

#### Scenario: Synthetic fixture
- **WHEN** tests run on a fixed synthetic frame with known probabilities
- **THEN** log loss matches a hand calculation within floating tolerance

### Requirement: Ablation

The system MUST run leave-one-group-out ablation comparing at least: market features only; market plus wind deviation features; market plus wind plus TV-BLEND deviation at the lead.

#### Scenario: Ablation table
- **WHEN** evaluation completes
- **THEN** the report lists each group's log loss per lead on identical intervals