"""Tests for the data-ingestion requirement "Configurable catalogue" (M0 task 1.3).

Reference: openspec/changes/m0-markets-core/specs/data-ingestion/spec.md.
"""

from __future__ import annotations

from datetime import date
from importlib.resources import files
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tuulivahti.cli import app
from tuulivahti.data.catalog import CatalogError, load_catalog

REPO_ROOT = Path(__file__).resolve().parent.parent
runner = CliRunner()

VALID = """\
version: 1
series:
  - key: wind_actual_3m
    source: fingrid
    source_id: 181
    unit: MW
    resolution_s: 180
    backfill_start: 2024-01-01
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "catalog.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_catalog__valid_entry_is_loaded_with_defaults(tmp_path):
    catalog = load_catalog(write(tmp_path, VALID))
    entry = catalog.get("wind_actual_3m")
    assert entry.source_id == "181"  # numeric YAML ids are handled as text
    assert entry.backfill_start == date(2024, 1, 1)
    assert (entry.forecast, entry.snapshot, entry.not_as_of) == (False, False, False)
    assert entry.entity_id == "FI"


def test_catalog__adding_a_series(tmp_path):
    extra = """\
  - key: consumption_15m
    source: fingrid
    source_id: 124
    unit: MW
    resolution_s: 900
    backfill_start: 2024-01-01
"""
    catalog = load_catalog(write(tmp_path, VALID + extra))
    assert catalog.keys == ["wind_actual_3m", "consumption_15m"]
    assert [e.key for e in catalog.by_source("fingrid")] == catalog.keys


def test_catalog__invalid_entry_names_entry_and_field(tmp_path):
    text = VALID.replace("    unit: MW\n", "")
    with pytest.raises(CatalogError) as err:
        load_catalog(write(tmp_path, text))
    message = str(err.value)
    assert "series 'wind_actual_3m'" in message
    assert "field 'unit'" in message


def test_catalog__all_problems_are_reported_at_once(tmp_path):
    text = VALID + (
        "  - key: Bad-Key\n    source: fingrid\n    source_id: 1\n    unit: MW\n"
        "    resolution_s: 0\n    backfill_start: 2024-01-01\n"
    )
    with pytest.raises(CatalogError) as err:
        load_catalog(write(tmp_path, text))
    message = str(err.value)
    assert "field 'key'" in message
    assert "field 'resolution_s'" in message


def test_catalog__typo_in_field_name_is_rejected(tmp_path):
    text = VALID + "    snapshots: true\n"
    with pytest.raises(CatalogError, match="field 'snapshots'"):
        load_catalog(write(tmp_path, text))


def test_catalog__duplicate_key_is_rejected(tmp_path):
    entry = VALID.split("series:\n")[1]
    with pytest.raises(CatalogError, match="duplicate of entry #1"):
        load_catalog(write(tmp_path, VALID + entry))


def test_catalog__forecast_must_declare_issue_rule(tmp_path):
    text = VALID + "    forecast: true\n"
    with pytest.raises(CatalogError, match="field 'issue_rule'"):
        load_catalog(write(tmp_path, text))


def test_catalog__snapshot_requires_forecast_and_fetch_time(tmp_path):
    with pytest.raises(CatalogError, match="field 'snapshot'"):
        load_catalog(write(tmp_path, VALID + "    snapshot: true\n"))
    wrong_rule = VALID + (
        "    forecast: true\n    snapshot: true\n    issue_rule: day_ahead_noon_helsinki\n"
    )
    with pytest.raises(CatalogError, match="issue_rule: fetch_time"):
        load_catalog(write(tmp_path, wrong_rule))


def test_catalog__observations_have_no_issue_rule(tmp_path):
    with pytest.raises(CatalogError, match="only forecast series"):
        load_catalog(write(tmp_path, VALID + "    issue_rule: fetch_time\n"))


def test_catalog__not_a_catalogue_file(tmp_path):
    with pytest.raises(CatalogError, match="'series' list"):
        load_catalog(write(tmp_path, "hello: world\n"))
    with pytest.raises(CatalogError, match="not valid YAML"):
        load_catalog(write(tmp_path, "series: [unclosed\n"))
    with pytest.raises(CatalogError, match="not found"):
        load_catalog(tmp_path / "missing.yaml")


def test_catalog__shipped_catalogue_is_valid_and_matches_packaged_default():
    shipped = REPO_ROOT / "config" / "catalog.yaml"
    catalog = load_catalog(shipped)
    assert {"wind_fcst_fg_da", "wind_fcst_fg_rt"} <= set(catalog.keys)
    assert catalog.get("wind_fcst_fg_rt").snapshot is True
    packaged = (files("tuulivahti") / "defaults" / "catalog.yaml").read_text(encoding="utf-8")
    assert packaged == shipped.read_text(encoding="utf-8")


def test_catalog__cli_fails_naming_the_entry(tmp_path):
    path = write(tmp_path, VALID.replace("    unit: MW\n", ""))
    result = runner.invoke(app, ["catalog", "--path", str(path)])
    assert result.exit_code == 1
    assert "wind_actual_3m" in result.output and "unit" in result.output


def test_catalog__cli_lists_valid_entries():
    result = runner.invoke(app, ["catalog", "--path", str(REPO_ROOT / "config" / "catalog.yaml")])
    assert result.exit_code == 0
    assert "wind_fcst_fg_rt" in result.stdout
    assert "series OK" in result.stdout


SNAPSHOT = """\
  - key: wind_fcst_fg_rt
    source: fingrid
    source_id: 245
    unit: MW
    resolution_s: 900
    backfill_start: 2024-01-01
    forecast: true
    snapshot: true
    issue_rule: fetch_time
"""


def test_catalog__snapshot_series_must_declare_its_horizon(tmp_path):
    with pytest.raises(CatalogError, match="snapshot_horizon_s"):
        load_catalog(write(tmp_path, VALID + SNAPSHOT))
    ok = load_catalog(write(tmp_path, VALID + SNAPSHOT + "    snapshot_horizon_s: 259200\n"))
    assert ok.get("wind_fcst_fg_rt").snapshot_horizon_s == 259_200


def test_catalog__horizon_only_for_snapshot_series(tmp_path):
    text = VALID + "    snapshot_horizon_s: 3600\n"
    with pytest.raises(CatalogError, match="only snapshot series have a horizon"):
        load_catalog(write(tmp_path, text))
