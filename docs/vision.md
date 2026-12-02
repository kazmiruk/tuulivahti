# Vision

## Summary

Tuulivahti is a source-available system (noncommercial licence) that, every 10 minutes, estimates wind at turbine height and Finnish wind production for the next 0–4 hours from open weather forecasts, ground observations, satellite cloud-motion vectors and live production data. Its purpose is not to beat meteorological agencies on average accuracy but to **detect deviations from the official forecast earlier** than they appear in Fingrid's rolling forecast and in balancing prices.

> Wind forecast error is a main driver of imbalance in Finland. Tuulivahti measures whether satellites can see that error coming earlier than the official forecast — how many minutes earlier, and what it is worth in euros.

![Lead-time concept](images/lead-time-concept.svg)

*What "earlier" means: the first issue time at which a forecast shows at least half of the ramp (illustrative data).*

## Problem

- Finland has a large, fast-growing wind fleet and a volatile balancing market; wind deviations move system imbalance and mFRR and imbalance prices.
- Everyone sees the same free official forecasts: Fingrid's day-ahead wind forecast and its rolling forecast, updated every 15 minutes with park measurements and several weather providers.
- Weather models arrive hours late and update four times a day. Satellites see clouds and their motion every 10 minutes, including weather systems approaching wind areas before production changes.

![Information freshness](images/information-freshness.svg)

*The gap the project targets: between model runs, only observations are fresh.*

## Users

- Battery optimisers and traders: early signal of system imbalance direction and balancing-price spikes 15–120 minutes ahead.
- Wind and hybrid asset owners: smaller imbalance through earlier intraday corrections.
- Researchers and students: as-of-correct open data and a reproducible benchmark against the official forecast.

## What "better" means

1. Earlier: ramps and forecast breaks detected before Fingrid's rolling forecast reflects them (lead-time gain).
2. Useful where it costs money: gains concentrated on ramps and price spikes, measured in euros.
3. Honest: baselines, ablation without satellites, as-of-correct data, uncertainty intervals.

## Goals

- As-of-correct data collection for Finland.
- A 10-minute analysis and nowcast cycle with early-warning outputs.
- A fair benchmark against Fingrid, in minutes and euros.
- A reproducible report and an article.

## Non-goals

- Paid data, trading functionality, hosted public service in v1.
- Per-turbine SCADA data.
- Dashboards beyond a static HTML report in v1.
- Countries other than Finland in v1 (design must not block SE/EE).

## Honest framing (applies to every public output)

- Costs are hypothetical: real portfolios trade on their own forecasts and positions, which are not public.
- National errors are smoothed across parks; per-park effects would be larger.
- Intraday corrections are valued with an assumed spread unless open intraday prices exist.
- Results apply to Finland and the evaluated period only.
