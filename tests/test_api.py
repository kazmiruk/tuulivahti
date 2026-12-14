"""Local read-only API (M6 tasks 6.x): one test per scenario of specs/demo-api/spec.md.

Synthetic data only; the application is created on a temporary project and driven in process.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

from conftest import T0
from tuulivahti.api.app import LOOPBACK_HOSTS, create_app
from tuulivahti.config import NowcastConfig, ProjectPaths
from tuulivahti.data.catalog import load_catalog
from tuulivahti.data.store import Store
from tuulivahti.data.vectors import VECTOR_SCHEMA, VectorStore
from tuulivahti.engine.blend_job import write_evaluation
from tuulivahti.engine.curve import PowerCurve
from tuulivahti.engine.job import fit_to_json, series_rows, write_json
from tuulivahti.engine.nowcast import MonthFit

ROOT = Path(__file__).resolve().parent.parent
NOW = T0 + timedelta(days=2)
LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)
SECRET = "very-secret-token-value-123"


def forecast_rows() -> pl.DataFrame:
    """Two cycles, leads 15 and 60 minutes, for four target intervals, one of them replay."""
    rows = []
    for k in range(4):
        target = T0 + timedelta(minutes=15 * k)
        for lead in (15, 60):
            rows.append(
                {
                    "issued_at_utc": target - timedelta(minutes=lead),
                    "target_start_utc": target,
                    "lead_min": lead,
                    "w_bg": 8.0,
                    "r": 0.5,
                    "sigma_w": 0.8,
                    "p10_mw": 700.0,
                    "p50_mw": 800.0 + lead,
                    "p90_mw": 900.0,
                    "bg_curve_mw": 750.0,
                    "persistence_mw": 780.0,
                    "capacity_mw": 5000.0,
                    "replay": True,
                }
            )
    return pl.DataFrame(rows).with_columns(pl.col("lead_min").cast(pl.Int32))


@pytest.fixture
def project(tmp_path: Path, make_frame) -> ProjectPaths:
    root = tmp_path / "project"
    shutil.copytree(ROOT / "config", root / "config")
    paths = ProjectPaths(
        root=root,
        config_dir=root / "config",
        data_dir=root / "data",
        cache_dir=root / "cache",
        reports_dir=root / "reports",
    )
    store = Store(paths.data_dir, load_catalog(paths.config_dir / "catalog.yaml"))
    store.upsert(make_frame("wind_actual_15m", start=T0, n=4, value=810.0))
    store.upsert(make_frame("wind_actual_3m", start=T0, n=20, step_s=180, value=810.0))
    store.upsert(make_frame("wind_fcst_fg_da", start=T0, n=4, value=1000.0, issued_at=LONG_AGO))
    store.upsert(
        make_frame("wind_fcst_fg_da", start=T0, n=4, value=900.0, issued_at=T0 - timedelta(hours=1))
    )
    store.upsert(make_frame("da_price_fi", start=T0, n=1, step_s=3600, value=50.0, unit="EUR/MWh"))
    store.upsert(make_frame("imbalance_price", start=T0, n=4, value=80.0, unit="EUR/MWh"))
    store.upsert(make_frame("wind_capacity_fcst_basis", start=T0, n=1, step_s=3600, value=5000.0))
    store.upsert(
        make_frame("amv_count_low", start=T0, n=4, step_s=1800, value=120.0, entity_id="finland")
    )
    for frame in series_rows(forecast_rows(), NowcastConfig(), NOW).values():
        store.upsert(frame)
    directory = paths.data_dir / "nowcast"
    (directory / "forecasts").mkdir(parents=True)
    forecast_rows().write_parquet(directory / "forecasts" / "2026-12.parquet")
    curve = PowerCurve(np.array([0.0, 4.0, 8.0, 12.0, 20.0]), np.array([0.0, 0.05, 0.4, 0.9, 0.95]))
    fit = MonthFit(
        month=T0.date(),
        curve=curve,
        tau_s=5400.0,
        sigma_y=0.02,
        sigma_clim=1.2,
        train_pairs=900,
        tune_mae={"90/0.02": 0.01},
        tune_mae_background=0.02,
    )
    write_json(directory / "fits.json", [fit_to_json(fit)])
    pl.DataFrame(
        {"lead_min": [60], "variant": ["tv-kf"], "period": ["all"], "mae_mw": [100.0]}
    ).write_parquet(directory / "metrics.parquet")
    vectors = VectorStore(paths.data_dir / "amv")
    ts = pl.Series([T0]).dt.cast_time_unit("us").dt.replace_time_zone("UTC")
    vectors.write(
        T0,
        pl.DataFrame(
            {
                "slot_utc": ts.extend_constant(T0, 3),
                "ingested_utc": ts.extend_constant(T0 + timedelta(minutes=30), 3),
                "product_id": ["p"] * 4,
                "channel": [10] * 4,
                "lat": [60.0, 61.0, 62.0, 63.0],
                "lon": [25.0, 26.0, 27.0, 28.0],
                "pressure_hpa": [800.0, 700.0, 500.0, None],
                "speed": [10.0, 12.0, 14.0, 200.0],
                "direction": [270.0] * 4,
                "u": [10.0, 12.0, 14.0, 5.0],
                "v": [0.0, 0.0, 0.0, 0.0],
                "qi1": [90.0, 40.0, 95.0, 90.0],
                "qi2": [90.0] * 4,
            },
            schema=VECTOR_SCHEMA,
        ),
    )
    return paths


@pytest.fixture
def client(project: ProjectPaths) -> TestClient:
    return TestClient(create_app(project, now=lambda: NOW), raise_server_exceptions=False)


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def test_demo_api__health_and_openapi_description(client):
    assert client.get("/api/v1/health").json()["status"] == "ok"
    spec = client.get("/api/v1/openapi.json").json()
    assert "/api/v1/forecast" in spec["paths"]
    methods = {m for item in spec["paths"].values() for m in item}
    assert methods == {"get"}


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_demo_api__write_attempt_gets_405(client, project, method):
    before = sorted(p.name for p in project.data_dir.rglob("*") if p.is_file())
    response = getattr(client, method)("/api/v1/series/wind_actual_15m")
    assert response.status_code == 405
    assert sorted(p.name for p in project.data_dir.rglob("*") if p.is_file()) == before


def test_demo_api__as_of_query_uses_only_rows_issued_before(client):
    target = T0 + timedelta(minutes=30)
    params = {"start": iso(target), "end": iso(target + timedelta(minutes=15))}
    early = client.get(
        "/api/v1/forecast", params={**params, "as_of": iso(target - timedelta(minutes=45))}
    )
    body = early.json()
    assert body["count"] == 1
    assert body["forecasts"]["lead_min"] == [60]  # the 15-minute cycle was not issued yet
    assert body["forecasts"]["replay"] == [True] and body["contains_replay"] is True
    late = client.get("/api/v1/forecast", params={**params, "as_of": iso(NOW)}).json()
    assert late["forecasts"]["lead_min"] == [15]  # newest issue per target interval


def test_demo_api__lead_range_filters_forecasts(client):
    body = client.get(
        "/api/v1/forecast",
        params={
            "start": iso(T0),
            "end": iso(T0 + timedelta(hours=1)),
            "min_lead": 30,
            "max_lead": 90,
        },
    ).json()
    assert set(body["forecasts"]["lead_min"]) == {60}


def test_demo_api__series_as_of_hides_rows_issued_later(client):
    params = {"start": iso(T0), "end": iso(T0 + timedelta(hours=1))}
    full = client.get("/api/v1/series/wind_fcst_fg_da", params=params).json()
    assert full["series"]["FI"]["v"] == [900.0] * 4
    old = client.get(
        "/api/v1/series/wind_fcst_fg_da", params={**params, "as_of": iso(T0 - timedelta(hours=2))}
    ).json()
    assert old["series"]["FI"]["v"] == [1000.0] * 4


def test_demo_api__unknown_series_is_404_and_naive_time_is_400(client):
    assert client.get("/api/v1/series/nope").status_code == 404
    bad = client.get("/api/v1/series/wind_actual_15m", params={"start": "2026-12-01T00:00:00"})
    assert bad.status_code == 400 and "request_id" in bad.json()


def test_demo_api__compare_joins_actual_and_day_ahead(client):
    body = client.get(
        "/api/v1/nowcast/compare",
        params={"start": iso(T0), "end": iso(T0 + timedelta(hours=1)), "lead_min": 60},
    ).json()
    cols = body["columns"]
    assert body["count"] == 4 and cols["actual_mw"] == [810.0] * 4
    assert cols["fg_da_mw"] == [900.0] * 4 and body["contains_replay"] is True


def test_demo_api__savings_summary_and_assumptions(client):
    body = client.get(
        "/api/v1/savings",
        params={"start": iso(T0), "end": iso(T0 + timedelta(hours=1)), "spread": [0, 5]},
    ).json()
    assert body["missing_inputs"] == []
    assert [s["spread_eur_per_mwh"] for s in body["by_spread"]] == [0.0, 5.0]
    variants = {r["variant"] for r in body["by_spread"][0]["summary"]}
    assert {"fg-da", "fg-da+tv-kf", "fg-da+bg-curve", "fg-da+persistence"} <= variants
    assert body["assumptions"]["fee_eur_per_mwh"] > 0 and "replay" in body["replay_note"]
    assert body["daily"]["fg-da"]["cumulative_cost_eur"]
    # imbalance 80 vs day-ahead 50: every interval is in the "above day-ahead" regime
    assert {r["regime"] for r in body["by_regime"]} == {"imbalance price above day-ahead"}
    assert body["monthly"][0]["month"] == "2026-12"


def test_demo_api__prices_missing_is_named_not_zero(tmp_path, project):
    shutil.rmtree(project.data_dir / "raw" / "series" / "key=da_price_fi")
    client = TestClient(create_app(project, now=lambda: NOW), raise_server_exceptions=False)
    body = client.get(
        "/api/v1/savings", params={"start": iso(T0), "end": iso(T0 + timedelta(hours=1))}
    ).json()
    assert "da_price_fi" in body["missing_inputs"]
    assert all(row["cost_eur"] is None for row in body["by_spread"][0]["summary"])


def test_demo_api__wind_chain_shows_not_invertible_as_missing(client):
    body = client.get(
        "/api/v1/wind/chain", params={"start": iso(T0), "end": iso(T0 + timedelta(hours=1))}
    ).json()
    cols = body["columns"]
    assert cols["w_hat"] == [8.5] * 4
    # share 810/5000 = 0.16 lies in the steep part (10-85 % of the 0.95 plateau): invertible
    assert all(v is not None for v in cols["w_eff"])
    assert 4.0 < cols["w_eff"][0] < 8.0
    flat = client.get(
        "/api/v1/wind/chain", params={"start": iso(T0), "end": iso(T0 + timedelta(days=90))}
    )
    assert flat.status_code == 400


def test_demo_api__satellite_vectors_report_rejected_with_reasons(client):
    body = client.get("/api/v1/satellite/vectors", params={"slot": iso(T0), "min_qi": 60}).json()
    assert body["total"] == 4 and body["accepted"] == 2
    assert body["rejected"] == {
        "missing_pressure_or_wind": 1,
        "low_quality_index": 1,
        "implausible_speed": 0,
    }
    assert (
        client.get(
            "/api/v1/satellite/vectors", params={"slot": iso(T0 + timedelta(days=9))}
        ).status_code
        == 404
    )
    coverage = client.get(
        "/api/v1/satellite/coverage", params={"start": iso(T0), "end": iso(T0 + timedelta(hours=3))}
    ).json()
    assert coverage["series"]["amv_count_low:finland"]["mean_per_slot"] == [120.0, 120.0]


def test_demo_api__sources_page_marks_stale_series(client):
    body = client.get("/api/v1/sources").json()
    by_key = {s["key"]: s for s in body["series"]}
    assert by_key["wind_actual_15m"]["status"] == "stale"  # last row is 47 h old
    assert by_key["wind_actual_15m"]["licence"]
    assert by_key["era5_wind100"]["status"] == "empty" if "era5_wind100" in by_key else True
    assert {d["name"] for d in body["datasets"]} == {"amv_vectors", "nowcast"}
    assert {a["source"] for a in body["attribution"]} >= {"fingrid", "eumetsat"}


def test_demo_api__attribution_in_responses_with_source_data(client):
    for url in (
        "/api/v1/forecast",
        "/api/v1/nowcast/metrics",
        "/api/v1/horizon",
        "/api/v1/series/wind_actual_15m",
    ):
        body = client.get(url).json()
        assert body["attribution"], url
        assert all(a["licence"] and a["attribution"] for a in body["attribution"])
    names = {a["source"] for a in client.get("/api/v1/attribution").json()["attribution"]}
    assert {"fingrid", "ecmwf", "eumetsat"} <= names


def test_demo_api__default_binding_is_loopback_only():
    assert {"127.0.0.1", "::1", "localhost"} == LOOPBACK_HOSTS
    from typer.testing import CliRunner

    from tuulivahti.cli import app

    result = CliRunner().invoke(app, ["serve", "--host", "0.0.0.0"])
    assert result.exit_code != 0 and "refusing" in result.output


def test_demo_api__error_path_is_generic_and_leaks_nothing(project, monkeypatch):
    monkeypatch.setenv("FINGRID_API_KEY", SECRET)
    monkeypatch.setenv("ENTSOE_TOKEN", SECRET)
    app = create_app(project, now=lambda: NOW)

    def boom(*_args, **_kwargs):
        raise RuntimeError(f"token={SECRET}")

    monkeypatch.setattr("tuulivahti.api.access.Access.latest_nowcast", boom)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/api/v1/nowcast/latest")
    assert response.status_code == 500
    body = response.json()
    assert body["error"] == "internal error" and body["request_id"]
    assert response.headers["X-Request-ID"] == body["request_id"]
    assert SECRET not in response.text
    for url in ("/api/v1/sources", "/api/v1/health", "/api/v1/nowcast/metrics", "/api/v1/horizon"):
        assert SECRET not in client.get(url).text
    assert json.dumps(body).count(SECRET) == 0


def test_demo_api__request_budget_reads_limiter_state(client, project):
    state = project.data_dir / "state"
    state.mkdir(parents=True)
    stamps = [NOW.timestamp() - 60, NOW.timestamp() - 3600, NOW.timestamp() - 90000]
    (state / "fingrid_ratelimit.json").write_text(json.dumps(stamps))
    body = client.get("/api/v1/budget").json()
    assert body["limiters"][0]["source"] == "fingrid" and body["limiters"][0]["used_last_24h"] == 2


def test_demo_api__nowcast_range_for_default_periods(client):
    body = client.get("/api/v1/nowcast/range").json()
    assert body["available"] and body["all_replay"] is True
    assert body["first_target_utc"].startswith("2026-12-01T00:00")


PAGES = ["index.html", "chain.html", "forecast.html", "horizon.html", "savings.html", "method.html"]


@pytest.mark.parametrize("page", PAGES)
def test_demo_ui__pages_are_served_and_link_to_the_limits_page(client, page):
    response = client.get(f"/{page}")
    assert response.status_code == 200 and "common.js" in response.text
    assert "initPage(" in response.text
    nav = client.get("/common.js").text
    assert '"method.html"' in nav and "limits" in nav  # header link on every page


def test_demo_ui__method_page_states_what_is_missing_and_the_satellite_status(client):
    text = client.get("/method.html").text
    for phrase in (
        "rolling forecast",
        "intraday prices",
        "Satellite imagery",
        "No. The Kalman filter",
    ):
        assert phrase in text


def test_demo_ui__horizon_page_names_the_criterion_and_the_replay_live_split(client):
    text = client.get("/horizon.html").text
    for phrase in ("hold-out", "95 %", "Replay:", "Live rows", "euro gap", "per lead"):
        assert phrase in text


def test_demo_ui__no_external_resources_are_loaded(client):
    for page in [*PAGES, "common.js", "app.css"]:
        body = client.get(f"/{page}").text
        loaded = [
            line
            for line in body.splitlines()
            if ("src=" in line or "href=" in line or "url(" in line) and "http" in line
        ]
        assert not [ln for ln in loaded if "http://" in ln or "https://" in ln], page
    assert client.get("/vendor/uplot/uPlot.iife.min.js").status_code == 200


def test_demo_api__satellite_vectors_carry_the_model_wind_and_departure(project, client):
    """With a model run for the slot the vectors come with model u and v and a departure summary."""
    from test_departures import linear_u, linear_v, run_frame
    from tuulivahti.sources.ecmwf_levels import LevelStore

    init = T0 - timedelta(hours=12)  # 12 UTC of the previous day; steps cover T0
    uploaded = {step: init + timedelta(hours=7.5) for step in (6, 9, 12, 15, 18, 21, 24)}
    LevelStore(project.cache_dir / "ecmwf_levels").write_run(
        init, run_frame(init, uploaded, linear_u, linear_v)
    )
    body = client.get("/api/v1/satellite/vectors", params={"slot": iso(T0), "min_qi": 60}).json()
    assert body["model_run_utc"] == init.isoformat()
    assert body["compared"] == 2 and body["departure"] == []  # too few vectors for a box value
    model = body["vectors"]["model_u"]
    assert len(model) == 2 and all(v is not None for v in model)


def test_demo_api__satellite_departures_series(project, client, make_frame):
    store = Store(project.data_dir, load_catalog(project.config_dir / "catalog.yaml"))
    frame = make_frame("amv_count_low", start=T0, n=4, step_s=1800, value=1.0, entity_id="upwind")
    frame = frame.with_columns(
        pl.lit("amv_dep_bias_mid").alias("key"),
        pl.lit("tuulivahti").alias("source"),
        pl.lit("dep-bias-mid").alias("source_id"),
        pl.lit("m/s").alias("unit"),
        pl.Series("value", [1.0, 2.0, 3.0, 4.0]),
    )
    store.upsert(frame)
    body = client.get(
        "/api/v1/satellite/departures",
        params={"start": iso(T0), "end": iso(T0 + timedelta(hours=3))},
    ).json()
    assert body["series"]["bias_mid:upwind"]["mean"] == [1.5, 3.5]


def test_demo_api__satellite_gate_reports_the_verdict(client):
    body = client.get("/api/v1/satellite/gate").json()
    assert body["stored_slots"] >= 1
    assert body["decision"]["share"] is not None
    assert body["go"] in (True, False)
    assert "rule" in body and body["attribution"]


def test_demo_api__savings_window_edges_off_the_grid_are_floored(client):
    body = client.get(
        "/api/v1/savings",
        params={
            "start": iso(T0 + timedelta(minutes=7, seconds=13)),
            "end": iso(T0 + timedelta(hours=1, minutes=4, seconds=59)),
            "spread": [0],
        },
    ).json()
    assert body["excluded"].get("missing_da_price", 0) == 0
    assert body["intervals_total"] > 0


def write_blend(paths: ProjectPaths) -> None:
    """Horizon outputs as `vahti blend` leaves them: tables, fits, replay and live rows."""
    table = pl.DataFrame(
        {
            "lead_min": [60],
            "period": ["test"],
            "blend_mae": [90.0],
            "persistence_mae": [100.0],
            "fg_da_mae": [110.0],
            "best_open_mae": [100.0],
            "gain": [0.1],
        }
    )
    ablation = pl.DataFrame(
        {
            "lead_min": [60],
            "best_open": ["persistence"],
            "best_open_mae": [100.0],
            "gain::all": [0.1],
        }
    )
    rec = pl.DataFrame(
        {
            "lead_min": [60],
            "recommended": ["combination"],
            "criterion_met": [True],
            "test_gain": [0.1],
            "holdout_gain": [0.05],
            "test_euro_gap": [2.0],
            "holdout_euro_gap": [1.0],
            "test_euro_ci_low": [0.5],
            "test_euro_ci_high": [3.0],
        }
    )
    write_evaluation(paths.data_dir / "nowcast", table, ablation, rec)
    utc = pl.Datetime("us", "UTC")

    def row(issued: datetime, replay: bool) -> dict[str, object]:
        return {
            "issued_at_utc": issued,
            "target_start_utc": issued + timedelta(minutes=60),
            "lead_min": 60,
            "replay": replay,
        }

    forecasts = pl.DataFrame(
        [
            row(T0 - timedelta(days=10), True),
            row(T0 - timedelta(days=5), True),
            row(T0 + timedelta(days=1), False),
            row(T0 + timedelta(days=2, hours=1), False),
        ]
    ).with_columns(pl.col("issued_at_utc", "target_start_utc").cast(utc))
    forecasts.write_parquet(paths.data_dir / "nowcast" / "blend" / "forecasts.parquet")
    fits = pl.DataFrame(
        {
            "fit_month": [datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 4, tzinfo=UTC)],
            "lead_min": [60, 60],
            "available": [True, True],
            "n_rows": [2500, 2600],
            "train_from": [datetime(2026, 5, 1, tzinfo=UTC)] * 2,
            "unavailable_reason": ["", ""],
            "w_tv-kf": [0.4, 0.5],
            "w_bg-curve": [0.1, 0.1],
            "w_fg-da": [0.2, 0.3],
        }
    ).with_columns(pl.col("fit_month", "train_from").cast(utc))
    fits.write_parquet(paths.data_dir / "nowcast" / "blend" / "fits.parquet")


def test_demo_api__horizon_unavailable_until_the_evaluation_is_written(client):
    body = client.get("/api/v1/horizon").json()
    assert body["available"] is False
    assert "vahti blend --evaluate" in body["note"]
    assert body["attribution"]


def test_demo_api__horizon_splits_replay_and_live_and_hides_later_rows(project, client):
    write_blend(project)
    body = client.get("/api/v1/horizon").json()
    assert body["available"] and body["labels"]["evaluation"] == "replay"
    assert body["labels"]["replay_rows"] == 2
    assert body["labels"]["live_rows"] == 1  # the cycle issued after NOW is hidden
    assert body["recommendation"][0]["recommended"] == "combination"
    assert body["evaluation"][0]["lead_min"] == 60
    assert body["weights"]["w_tv-kf"] == [0.4]  # the fit of 4 December is not known yet
    november = int(datetime(2026, 11, 1, tzinfo=UTC).timestamp() * 1000)
    assert body["weights"]["fit_month"] == [november]
    assert body["criterion"]["inputs"] == ["tv-kf", "bg-curve", "fg-da"]


def test_demo_api__horizon_as_of_limits_weights_and_live_rows_to_the_past(project, client):
    write_blend(project)
    body = client.get("/api/v1/horizon", params={"as_of": iso(T0 - timedelta(days=7))}).json()
    assert body["labels"]["replay_rows"] == 1
    assert body["labels"]["live_rows"] == 0 and body["labels"]["live_first_ms"] is None
    assert len(body["weights"]["w_tv-kf"]) == 1
    # the evaluation itself is the whole replay, not filtered by as_of
    assert len(body["evaluation"]) == 1


def test_demo_api__horizon_rejects_naive_as_of(client):
    assert client.get("/api/v1/horizon", params={"as_of": "2026-12-01T00:00:00"}).status_code == 400
