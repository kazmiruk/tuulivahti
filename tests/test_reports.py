"""Tests for `vahti quality` and `vahti attribution` (M0 tasks 6.1-6.2).

Spec: openspec/changes/m0-markets-core/specs/data-ingestion/spec.md ("Data-quality report",
"Retired datasets", "Attribution") and asof-store ("Snapshot gap").
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest
from typer.testing import CliRunner

from conftest import T0, utc
from tuulivahti.cli import app
from tuulivahti.config import IngestConfig
from tuulivahti.report.attribution import render_attribution, sources_in_store
from tuulivahti.report.quality import build_report, render_markdown
from tuulivahti.sources.base import LicenceInfo

CFG = IngestConfig()
NOW = T0 + timedelta(hours=12)


def series_of(report, key):
    return next(s for s in report.series if s.key == key)


def test_data_quality_report__source_gap_is_listed_and_not_filled(store, make_frame):
    before = make_frame(n=8, start=T0)  # 00:00-02:00
    after = make_frame(n=8, start=T0 + timedelta(hours=5))  # 05:00-07:00, 3 h hole
    store.upsert(pl.concat([before, after]))
    q = series_of(build_report(store, CFG, now=NOW), "wind_actual_15m")
    assert q.intervals_present == 16 and q.intervals_expected == 28  # 12 quarter-hours missing
    assert q.gap_count == 1 and q.gaps[0].missing_intervals == 12
    assert (q.gaps[0].start, q.gaps[0].end) == (utc(2026, 12, 1, 2), utc(2026, 12, 1, 5))
    assert store.row_count("wind_actual_15m") == 16  # raw data is not filled
    text = render_markdown(build_report(store, CFG, now=NOW))
    assert "2026-12-01 02:00 → 2026-12-01 05:00 (12 intervals)" in text


def test_data_quality_report__short_gaps_count_as_missing_but_are_not_listed(store, make_frame):
    rows = make_frame(n=10)
    rows = rows.filter(
        ~pl.col("ts_start_utc").is_in([T0 + timedelta(minutes=45), T0 + timedelta(minutes=60)])
    )
    store.upsert(rows)  # two missing quarter-hours = exactly the threshold of 2
    q = series_of(build_report(store, CFG, now=NOW), "wind_actual_15m")
    assert q.gap_count == 0 and q.intervals_expected - q.intervals_present == 2


def test_data_quality_report__duplicates_overlaps_and_value_ranges(store, make_frame):
    frame = make_frame(n=6, value=lambda i: [10.0, 20.0, None, 40.0, 50.0, 60.0][i])
    store.upsert(frame)
    store.upsert(frame)  # a repeated update must not create duplicates
    overlapping = make_frame(n=2, step_s=900, start=T0 + timedelta(minutes=5), value=99.0)
    store.upsert(overlapping)  # intervals that start inside existing ones
    q = series_of(build_report(store, CFG, now=NOW), "wind_actual_15m")
    # each of the two shifted intervals overlaps its predecessor and is overlapped by its successor
    assert q.duplicates == 0 and q.overlaps == 4
    assert (q.value_min, q.value_max, q.value_nulls) == (10.0, 99.0, 1)


def test_data_quality_report__resolution_changes_and_flags_are_reported(store, make_frame):
    store.upsert(make_frame(n=4, step_s=3600, start=utc(2026, 11, 1, 0)))
    flagged = make_frame(n=4, step_s=900, start=utc(2026, 11, 1, 4)).with_columns(
        pl.lit("point_sample").alias("quality_flag")
    )
    store.upsert(flagged)
    q = series_of(build_report(store, CFG, now=NOW), "wind_actual_15m")
    assert q.resolution_changes == [(utc(2026, 11, 1, 4), 3600, 900)]
    assert q.resolutions == {900: 4, 3600: 4} and q.flags == {"point_sample": 4}
    text = render_markdown(build_report(store, CFG, now=NOW))
    assert (
        "Resolution change at 2026-11-01 04:00: 3600 s → 900 s" in text
        and "point_sample: 4" in text
    )


def test_data_quality_report__snapshot_gap_is_listed(store, make_frame):
    """No update ran for 60 minutes: the report lists the gap in snapshot cadence."""
    for minutes in (0, 15, 30, 90, 105):
        at = T0 + timedelta(minutes=minutes)
        store.upsert(make_frame("wind_fcst_fg_rt", start=at, n=4, issued_at=at, ingested_at=at))
    q = series_of(build_report(store, CFG, now=NOW), "wind_fcst_fg_rt")
    assert q.snapshots == 5 and q.snapshot_median_s == 900.0
    assert q.snapshot_gap_count == 1
    assert (q.snapshot_gaps[0].start, q.snapshot_gaps[0].end) == (
        T0 + timedelta(minutes=30),
        T0 + timedelta(minutes=90),
    )
    text = render_markdown(build_report(store, CFG, now=NOW))
    assert "Snapshot cadence gaps (1)" in text and "median cadence 15.0 min" in text


def test_data_quality_report__snapshot_forecast_coverage_uses_the_newest_issue(store, make_frame):
    for minutes in (0, 15):
        at = T0 + timedelta(minutes=minutes)
        store.upsert(make_frame("wind_fcst_fg_rt", start=at, n=8, issued_at=at, ingested_at=at))
    q = series_of(build_report(store, CFG, now=NOW), "wind_fcst_fg_rt")
    assert q.duplicates == 0 and q.overlaps == 0 and q.gap_count == 0
    assert q.intervals_present == 9  # distinct target quarter-hours


def test_retired_datasets__series_without_recent_data_is_marked(store, make_frame):
    store.upsert(
        make_frame("da_price_fi", n=4, step_s=3600, start=T0 - timedelta(days=3), unit="EUR/MWh")
    )
    store.upsert(make_frame("wind_actual_15m", n=4, start=NOW - timedelta(hours=1)))
    report = build_report(store, CFG, now=NOW)
    assert series_of(report, "da_price_fi").possibly_retired is True  # 3 days > 10 hours
    assert series_of(report, "wind_actual_15m").possibly_retired is False
    assert "possibly retired" in render_markdown(report)


def test_data_quality_report__catalogue_series_without_rows_are_listed(store, make_frame):
    store.upsert(make_frame(n=2))
    report = build_report(store, CFG, now=NOW)
    assert set(report.empty_keys) == {
        "wind_fcst_fg_da",
        "wind_fcst_fg_rt",
        "da_price_fi",
        "imbalance_price",
        "wind_capacity_fcst_basis",
        "era5_wind100",
    }
    assert "no stored rows" in render_markdown(report)


def test_data_quality_report__empty_store_renders(store):
    text = render_markdown(build_report(store, CFG, now=NOW))
    assert text.startswith("# Data quality report") and "no stored rows" in text


# ------------------------------------------------------------------ attribution


LICENCES = {
    "fingrid": LicenceInfo(
        "fingrid",
        "CC BY 4.0",
        "https://creativecommons.org/licenses/by/4.0/",
        "Contains data from Fingrid Open Data.",
        "limits apply",
    ),
    "entsoe": LicenceInfo(
        "entsoe",
        "ENTSO-E terms",
        "https://transparency.entsoe.eu/",
        "Source: ENTSO-E Transparency Platform.",
    ),
}


def test_attribution__mixed_sources_are_both_listed_with_licences_and_dates(store, make_frame):
    store.upsert(make_frame("wind_actual_15m", n=4, ingested_at=utc(2026, 11, 1, 6)))
    store.upsert(
        make_frame(
            "wind_actual_15m", n=4, start=T0 + timedelta(days=1), ingested_at=utc(2026, 12, 1, 6)
        )
    )
    store.upsert(
        make_frame(
            "da_price_fi", n=2, step_s=3600, unit="EUR/MWh", ingested_at=utc(2026, 11, 15, 6)
        )
    )
    uses = sources_in_store(store)
    assert [u.source for u in uses] == ["entsoe", "fingrid"]
    text = render_attribution(uses, LICENCES, generated_at=datetime(2026, 12, 2, tzinfo=UTC))
    assert "## fingrid" in text and "## entsoe" in text
    assert "[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)" in text
    assert "Accessed: 2026-11-01 to 2026-12-01 (8 rows stored)" in text
    assert "`da_price_fi`" in text and "`wind_actual_15m`" in text


def test_attribution__unrecorded_licence_is_called_out(store, make_frame):
    store.upsert(make_frame("da_price_fi", n=2, step_s=3600, unit="EUR/MWh"))
    text = render_attribution(sources_in_store(store), {})
    assert "Licence terms not recorded for `entsoe`" in text


def test_attribution__empty_store(store):
    assert "store is empty" in render_attribution(sources_in_store(store), LICENCES)


# ------------------------------------------------------------------ CLI


@pytest.fixture
def project(tmp_path, monkeypatch):
    for name in ("FINGRID_API_KEY", "ENTSOE_TOKEN", "VAHTI_DATA_DIR", "VAHTI_CACHE_DIR"):
        monkeypatch.delenv(name, raising=False)
    runner = CliRunner()
    assert runner.invoke(app, ["init", "--path", str(tmp_path)]).exit_code == 0
    return tmp_path


def test_data_quality_report__cli_writes_reports_quality_md(project, make_frame):
    from tuulivahti.data.catalog import load_catalog
    from tuulivahti.data.store import Store

    catalog = load_catalog(project / "config" / "catalog.yaml")
    frame = make_frame("wind_actual_15m", n=4).with_columns(pl.lit("75").alias("source_id"))
    Store(project / "data", catalog).upsert(frame)
    result = CliRunner().invoke(app, ["quality", "--path", str(project)])
    assert result.exit_code == 0, result.output
    report = (project / "reports" / "quality.md").read_text()
    assert (
        "## `wind_actual_15m` (FI)" in report and "catalogue series without data" in result.output
    )


def test_attribution__cli_writes_attribution_md(project, make_frame):
    from tuulivahti.data.catalog import load_catalog
    from tuulivahti.data.store import Store

    catalog = load_catalog(project / "config" / "catalog.yaml")
    Store(project / "data", catalog).upsert(make_frame("wind_actual_15m", n=4))
    result = CliRunner().invoke(app, ["attribution", "--path", str(project)])
    assert result.exit_code == 0, result.output
    text = (project / "ATTRIBUTION.md").read_text()
    assert "## fingrid" in text and "CC BY 4.0" in text and "Fingrid Open Data" in text
