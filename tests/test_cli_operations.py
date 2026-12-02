"""CLI-level tests for `vahti update` and `vahti backfill` (M0 tasks 5.1-5.2).

Each test builds a throw-away project with `vahti init`; plugins are faked or absent, so nothing
touches the network. Spec: data-ingestion ("Credentials", "Rate limits and resilience").
"""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from tuulivahti import cli
from tuulivahti.cli import app
from tuulivahti.sources.registry import Plugins

runner = CliRunner()


@pytest.fixture
def project(tmp_path, monkeypatch):
    for name in ("FINGRID_API_KEY", "ENTSOE_TOKEN", "VAHTI_DATA_DIR", "VAHTI_CACHE_DIR"):
        monkeypatch.delenv(name, raising=False)
    result = runner.invoke(app, ["init", "--path", str(tmp_path)])
    assert result.exit_code == 0
    return tmp_path


def test_credentials__missing_key_is_reported_and_exit_code_is_1(project):
    result = runner.invoke(app, ["update", "--path", str(project), "--key", "wind_actual_15m"])
    assert result.exit_code == 1
    assert "source fingrid unavailable: FINGRID_API_KEY is not set" in result.output
    assert "failed" in result.output and "wind_actual_15m" in result.output
    assert not (project / "data" / "raw" / "series").exists()  # nothing was fetched or written


def test_credentials__backfill_without_key_makes_no_request(project):
    result = runner.invoke(
        app,
        ["backfill", "--from", "2024-01-01", "--path", str(project), "--key", "wind_actual_15m"],
    )
    assert result.exit_code == 1 and "FINGRID_API_KEY is not set" in result.output


def test_configurable_catalogue__invalid_entry_stops_update_with_exit_code_2(project):
    catalog = project / "config" / "catalog.yaml"
    catalog.write_text(catalog.read_text().replace("    unit: MW\n", "", 1))
    result = runner.invoke(app, ["update", "--path", str(project)])
    assert result.exit_code == 2
    assert "field 'unit'" in result.output and "wind_actual_3m" in result.output


def test_data_ingestion__unknown_key_exits_with_code_2(project):
    result = runner.invoke(app, ["update", "--path", str(project), "--key", "nope"])
    assert result.exit_code == 2 and "unknown series key 'nope'" in result.output


def test_data_ingestion__bad_date_exits_with_code_2(project):
    result = runner.invoke(app, ["backfill", "--from", "yesterday", "--path", str(project)])
    assert result.exit_code == 2 and "2024-01-01" in result.output


def test_data_ingestion__update_with_a_fake_plugin_writes_and_reports(
    project, monkeypatch, make_frame
):
    from tuulivahti.data.catalog import load_catalog
    from tuulivahti.data.store import Store

    class Fake:
        name = "fingrid"

        def fetch(self, key, start, end):
            return make_frame(key, start=start, n=4)

        def snapshot(self, key):  # pragma: no cover - not requested
            raise AssertionError

        def licence(self):  # pragma: no cover
            raise AssertionError

    monkeypatch.setattr(
        cli,
        "build_plugins",
        lambda catalog, env, state_dir, paths=None: Plugins(available={"fingrid": Fake()}),
    )
    result = runner.invoke(app, ["update", "--path", str(project), "--key", "wind_actual_15m"])
    assert result.exit_code == 0, result.output
    assert "ok" in result.output and "rows=4 inserted=4" in result.output
    store = Store(project / "data", load_catalog(project / "config" / "catalog.yaml"))
    assert store.row_count("wind_actual_15m") == 4
    # a second run right away is not due (cadence), so it costs no request
    again = runner.invoke(app, ["update", "--path", str(project), "--key", "wind_actual_15m"])
    assert again.exit_code == 0 and "not_due=1" in again.output
