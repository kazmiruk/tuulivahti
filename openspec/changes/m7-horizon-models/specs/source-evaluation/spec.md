# Delta for source-evaluation

## Purpose

Measure, per lead, how accurate each open forecast and the combination are and what each source adds, with a rolling-origin protocol that cannot leak, so that every claim of improvement is a number with an interval and a negative result is as visible as a positive one.

## ADDED Requirements

### Requirement: Rolling-origin protocol
The evaluation SHALL score each test month with weights fitted on earlier months only, SHALL report the last months configured as hold-out (default two) separately from the other test months, and MUST NOT choose any setting (window, regularisation, input set) by looking at the hold-out.

#### Scenario: Hold-out reported apart
- **WHEN** the evaluation runs on 19 test months with the last two as hold-out
- **THEN** the output has one table for all test months and one for the hold-out, and settings in `config/blend.yaml` carry a note naming the months on which they were chosen

### Requirement: Error per lead against the best open forecast
For every lead the evaluation SHALL report the mean absolute error in MW of the combination, persistence, TV-KF, the background curve and FG-DA on the same set of intervals, name the better of persistence and FG-DA as the best open forecast, and report the relative gain of the combination over it.

#### Scenario: Same intervals
- **WHEN** an interval lacks one of the forecasts
- **THEN** it is dropped for every forecast in that lead's row, so all columns are computed on the same intervals

#### Scenario: Best open forecast changes with the lead
- **WHEN** persistence has the lowest error of the open forecasts at 30 minutes and FG-DA at 4 hours
- **THEN** the table names persistence in the 30-minute row and FG-DA in the 4-hour row

### Requirement: Significance by day
The evaluation SHALL report a 95 % bootstrap interval of the mean daily difference between the absolute errors of the combination and the best open forecast, resampling whole days, and the number of months in which the combination had the lower error.

#### Scenario: Interval includes zero
- **WHEN** the interval of a lead includes zero
- **THEN** the lead is reported as not distinguishable from the best open forecast and the success criterion is not met for it

### Requirement: Contribution of each source
The evaluation SHALL report, per lead, the error of the combination without each input in turn and of persistence plus FG-DA alone, as gain over the best open forecast.

#### Scenario: Leave one out
- **WHEN** the ablation runs
- **THEN** each row shows the gain of the full combination and of the combination without TV-KF, without the background curve and without FG-DA, each fitted with the same protocol

### Requirement: Success criterion in megawatts
On the test months and separately on the hold-out, a lead SHALL count the MW part as met only when the combination has a lower mean absolute error than the best open forecast. On the test months the 95 % bootstrap interval of the daily difference in absolute error (combination minus best open) SHALL lie below zero.

#### Scenario: Interval includes zero for MW
- **WHEN** the daily MW difference interval of a lead includes zero on the test months
- **THEN** the MW part of the success criterion is not met for that lead

### Requirement: Success criterion in euros
On the test months and separately on the hold-out, a lead SHALL count the euro part as met only when the combination saves more than the better open forecast in euros at `criterion_spread_eur_per_mwh` in `config/blend.yaml`. On the test months the 95 % bootstrap interval of the daily euro gap (combination minus better open, whole days) SHALL lie above zero. The better open forecast in euros is the larger of zero (FG-DA alone) and the euro saving of FG-DA with the persistence correction.

#### Scenario: Euro interval includes zero
- **WHEN** the euro gap at 4 hours is +2.0 points on the test months but its 95 % day interval runs from −10 to +11 points
- **THEN** the euro part is not met, the lead is not met overall, and the page states the gap and its interval

### Requirement: Recommendation when the criterion is not met
A lead is met only when every MW and euro condition holds. For a lead that is not met the system MUST publish the best open forecast by mean absolute error as that lead's recommendation and state the measured errors and euro savings.

#### Scenario: Not met at a lead
- **WHEN** the hold-out error of the combination is higher than that of FG-DA at 6 hours
- **THEN** the recommendation for 6 hours is FG-DA and the page states the measured numbers

#### Scenario: Lower error but higher cost
- **WHEN** the combination has the lower mean absolute error on the test months and on the hold-out at 60 minutes, but its euro saving at 5 EUR/MWh is below that of the persistence correction on the hold-out
- **THEN** the lead is not met, the recommendation is the best open forecast by error, and the page states the error and the euro saving of both in the same table

#### Scenario: Met at a lead
- **WHEN** every condition holds at a lead, including the euro interval above zero
- **THEN** the recommendation for that lead is the combination and the page states the gain in MW and the euro gap with its interval on both periods

### Requirement: Euro value of the combination
The settlement SHALL compute the variant `fg-da+tv-blend` with the same fee, spread and lead-time rules as the other variants, and the evaluation SHALL compute the euro saving of the combination and of the persistence correction per lead on the same intervals as its megawatt numbers, with the fee of `config/settle.yaml` and the criterion spread, and report them next to `fg-da+persistence` and `fg-da+tv-kf`.

#### Scenario: Same rules
- **WHEN** the variants are computed for a period
- **THEN** they use the same intervals (those with a day-ahead price, a correction and a measured production) and the same spread

#### Scenario: Evaluation matches settlement
- **WHEN** the evaluation and `vahti settle` are run for lead 60 minutes on the same test months at 5 EUR/MWh
- **THEN** the euro savings of persistence and of the combination agree to 0.5 points (measured in V21: 39.6 and 36.4 % in both)
