"""Tests for `vahti update` and `vahti backfill` orchestration (M0 tasks 5.1-5.2).

A fake plugin returns synthetic frames, so every failure mode (HTTP failure of one key, spent
budget, missing credentials) is exercised without network. Spec: data-ingestion ("Rate limits and
resilience", "Idempotent ingestion") and asof-store ("Snapshots of overwritten forecasts").
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from conftest import utc
from tuulivahti.config import IngestConfig
from tuulivahti.data.asof import apply_issue_rule
from tuulivahti.data.events import EventStore
from tuulivahti.ops import (
    EXIT_BUDGET,
    EXIT_FAILED,
    EXIT_OK,
    UpdateState,
    run_backfill,
    run_update,
)
from tuulivahti.sources.base import (
    AuthenticationError,
    BudgetExhausted,
    LicenceInfo,
    SourceUnavailable,
)
from tuulivahti.sources.checkpoint import Checkpoints
from tuulivahti.sources.registry import Plugins

CFG = IngestConfig()


class FakePlugin:
    """Source plugin that serves synthetic frames and can be told to fail per key."""

    name = "fingrid"

    def __init__(self, make_frame, catalog, now_fn):
        self.make_frame, self.catalog, self.now_fn = make_frame, catalog, now_fn
        self.fail: dict[str, Exception] = {}
        self.budget_after: int | None = None
        self.calls: list[tuple] = []

    def _maybe_fail(self, key):
        if key in self.fail:
            raise self.fail[key]
        if self.budget_after is not None and len(self.calls) > self.budget_after:
            raise BudgetExhausted("95 % of the daily budget used")

    def fetch(self, key, start, end):
        self.calls.append(("fetch", key, start, end))
        self._maybe_fail(key)
        entry = self.catalog.get(key)
        n = int((end - start).total_seconds() // entry.resolution_s)
        frame = self.make_frame(
            key,
            start=start,
            n=max(n, 0),
            step_s=entry.resolution_s,
            ingested_at=self.now_fn(),
            unit=entry.unit,
        )
        return apply_issue_rule(frame, entry, fetched_at=self.now_fn())

    def snapshot(self, key):
        self.calls.append(("snapshot", key))
        self._maybe_fail(key)
        entry = self.catalog.get(key)
        now = self.now_fn()
        start = now.replace(minute=now.minute - now.minute % 15, second=0, microsecond=0)
        frame = self.make_frame(
            key, start=start, n=8, step_s=entry.resolution_s, ingested_at=now, unit=entry.unit
        )
        return apply_issue_rule(frame, entry, fetched_at=now)

    def licence(self):
        return LicenceInfo("fingrid", "CC BY 4.0", "https://example.org", "Fingrid")


@pytest.fixture
def clockbox():
    box = {"now": utc(2026, 12, 2, 8, 0, 30)}
    return box


@pytest.fixture
def plugin(make_frame, catalog, clockbox):
    return FakePlugin(make_frame, catalog, lambda: clockbox["now"])


@pytest.fixture
def plugins(plugin):
    return Plugins(available={"fingrid": plugin}, unavailable={"entsoe": "ENTSOE_TOKEN is not set"})


FINGRID_KEYS = ["wind_actual_15m", "wind_fcst_fg_da", "wind_fcst_fg_rt"]


def update(catalog, store, plugins, tmp_path, now, **kwargs):
    state = UpdateState(tmp_path / "state" / "update.json")
    event_store = EventStore(store.data_dir, catalog)
    return run_update(
        catalog,
        store,
        event_store,
        plugins,
        state,
        CFG,
        now=now,
        keys=kwargs.pop("keys", FINGRID_KEYS),
        **kwargs,
    )


def test_idempotent_ingestion__repeated_update_without_new_data(
    catalog, store, plugins, tmp_path, clockbox
):
    now = clockbox["now"]
    first = update(catalog, store, plugins, tmp_path, now)
    rows_after_first = store.row_count()
    assert first.exit_code == EXIT_OK and first.count("ok") == 3
    # the same instant again, forced: observations/forecasts overwrite themselves, snapshot appends
    second = update(catalog, store, plugins, tmp_path, now, force=True)
    assert second.exit_code == EXIT_OK
    non_snapshot = store.row_count("wind_actual_15m") + store.row_count("wind_fcst_fg_da")
    assert non_snapshot == rows_after_first - store.row_count("wind_fcst_fg_rt")
    assert store.row_count("wind_fcst_fg_rt") == 8  # same fetch time -> same snapshot identity


def test_snapshots_of_overwritten_forecasts__update_appends_a_new_snapshot_each_quarter_hour(
    catalog, store, plugins, tmp_path, clockbox
):
    for minutes in (0, 15, 30):
        clockbox["now"] = utc(2026, 12, 2, 8, minutes, 20)
        report = update(
            catalog, store, plugins, tmp_path, clockbox["now"], keys=["wind_fcst_fg_rt"]
        )
        assert report.count("ok") == 1
    assert store.read("wind_fcst_fg_rt")["issued_at_utc"].n_unique() == 3


def test_snapshots_of_overwritten_forecasts__cadence_is_respected_when_run_every_five_minutes(
    catalog, store, plugins, plugin, tmp_path, clockbox
):
    start = utc(2026, 12, 2, 8, 0, 15)
    state = UpdateState(tmp_path / "state" / "update.json")
    for step in range(7):  # runs at 0, 5, ..., 30 minutes (with 10 s jitter on the quarter hours)
        now = start + timedelta(minutes=5 * step, seconds=-10 if step in (3, 6) else 0)
        clockbox["now"] = now
        run_update(
            catalog,
            store,
            EventStore(store.data_dir, catalog),
            plugins,
            state,
            CFG,
            now=now,
            keys=["wind_fcst_fg_rt"],
        )
    snapshots = [c for c in plugin.calls if c[0] == "snapshot"]
    assert len(snapshots) == 3  # 08:00, 08:15, 08:30 - not every 5 minutes, not skipped by jitter


def test_idempotent_ingestion__not_due_series_are_skipped(
    catalog, store, plugins, tmp_path, clockbox
):
    now = clockbox["now"]
    update(catalog, store, plugins, tmp_path, now)
    report = update(catalog, store, plugins, tmp_path, now + timedelta(minutes=5))
    assert report.count("not_due") == 3 and report.count("ok") == 0


def test_rate_limits_and_resilience__one_failing_key_does_not_stop_the_others(
    catalog, store, plugins, plugin, tmp_path, clockbox
):
    plugin.fail["wind_actual_15m"] = SourceUnavailable(
        "Fingrid /datasets/75/data: HTTP 503 after 5 attempts"
    )
    report = update(catalog, store, plugins, tmp_path, clockbox["now"])
    assert report.count("failed") == 1 and report.count("ok") == 2
    assert report.exit_code == EXIT_FAILED
    failed = next(o for o in report.outcomes if o.status == "failed")
    assert failed.key == "wind_actual_15m" and "503" in failed.detail
    assert store.row_count("wind_fcst_fg_rt") > 0 and store.row_count("wind_actual_15m") == 0


def test_rate_limits_and_resilience__failed_key_is_retried_on_the_next_run(
    catalog, store, plugins, plugin, tmp_path, clockbox
):
    plugin.fail["wind_actual_15m"] = SourceUnavailable("boom")
    update(catalog, store, plugins, tmp_path, clockbox["now"])
    del plugin.fail["wind_actual_15m"]
    report = update(catalog, store, plugins, tmp_path, clockbox["now"] + timedelta(minutes=5))
    ok = {o.key for o in report.outcomes if o.status == "ok"}
    assert ok == {"wind_actual_15m"}  # the others are not due yet; the failed one is retried


def test_rate_limits_and_resilience__unexpected_errors_are_reported_not_raised(
    catalog, store, plugins, plugin, tmp_path, clockbox
):
    plugin.fail["wind_fcst_fg_da"] = RuntimeError("surprise")
    report = update(catalog, store, plugins, tmp_path, clockbox["now"])
    assert report.count("failed") == 1 and report.count("ok") == 2
    assert "unexpected RuntimeError" in next(
        o.detail for o in report.outcomes if o.status == "failed"
    )


def test_credentials__authentication_failure_skips_the_rest_of_that_source(
    catalog, store, plugins, plugin, tmp_path, clockbox
):
    plugin.fail["wind_actual_15m"] = AuthenticationError("Fingrid rejected the API key (HTTP 401)")
    report = update(catalog, store, plugins, tmp_path, clockbox["now"])
    assert [o.status for o in report.outcomes] == ["failed", "budget", "budget"]
    assert len(plugin.calls) == 1  # no pointless retries with a bad key


def test_fingrid_daily_budget__update_stops_that_source_and_exits_with_code_3(
    catalog, store, plugins, plugin, tmp_path, clockbox
):
    plugin.budget_after = 1
    report = update(catalog, store, plugins, tmp_path, clockbox["now"])
    statuses = [o.status for o in report.outcomes]
    assert statuses == ["ok", "budget", "budget"]
    assert report.exit_code == EXIT_BUDGET


def test_credentials__missing_credentials_are_reported_per_key(
    catalog, store, plugins, tmp_path, clockbox
):
    report = update(
        catalog, store, plugins, tmp_path, clockbox["now"], keys=["da_price_fi", "wind_actual_15m"]
    )
    first = report.outcomes[0]
    assert first.status == "failed" and "ENTSOE_TOKEN is not set" in first.detail
    assert report.outcomes[1].status == "ok"
    assert report.unavailable == {"entsoe": "ENTSOE_TOKEN is not set"}


def test_data_ingestion__update_window_starts_before_the_newest_row(
    catalog, store, plugins, plugin, tmp_path, clockbox
):
    now = clockbox["now"]
    update(catalog, store, plugins, tmp_path, now, keys=["wind_actual_15m"])
    assert plugin.calls[0][2] == now - timedelta(hours=24)  # nothing stored yet: overlap from now
    assert plugin.calls[0][3] == now + timedelta(hours=36)
    newest = store.read("wind_actual_15m")["ts_start_utc"].max()
    later = newest + timedelta(days=2)  # a long outage: the newest row is older than "now"
    update(catalog, store, plugins, tmp_path, later, keys=["wind_actual_15m"])
    assert plugin.calls[1][2] == newest - timedelta(hours=24)  # gap is refetched with overlap


def test_data_ingestion__window_of_a_forecast_published_ahead_starts_from_now(
    catalog, store, plugins, plugin, tmp_path, clockbox
):
    now = clockbox["now"]
    update(catalog, store, plugins, tmp_path, now, keys=["wind_fcst_fg_da"])
    later = now + timedelta(hours=6)
    update(catalog, store, plugins, tmp_path, later, keys=["wind_fcst_fg_da"])
    # stored rows reach 36 h into the future, yet the next window still starts at later - 24 h
    assert plugin.calls[-1][2] == later - timedelta(hours=24)


def test_data_ingestion__unknown_key_names_the_key(catalog, store, plugins, tmp_path, clockbox):
    with pytest.raises(KeyError, match="unknown series key 'nope'"):
        update(catalog, store, plugins, tmp_path, clockbox["now"], keys=["nope"])


# ----------------------------------------------------------------- backfill


def backfill(catalog, store, plugins, tmp_path, **kwargs):
    event_store = EventStore(store.data_dir, catalog)
    return run_backfill(
        catalog,
        store,
        event_store,
        plugins,
        Checkpoints(tmp_path / "state" / "cp"),
        start=kwargs.pop("start", date(2026, 11, 1)),
        end=kwargs.pop("end", date(2026, 12, 1)),
        now=utc(2026, 12, 2),
        keys=kwargs.pop("keys", ["wind_actual_15m"]),
        **kwargs,
    )


def test_fingrid_daily_budget__backfill_stops_saves_a_checkpoint_and_resumes(
    catalog, store, plugins, plugin, tmp_path
):
    start, end = date(2026, 1, 1), date(2026, 12, 1)  # 334 days -> two 208-day windows
    plugin.budget_after = 1  # the second chunk is refused
    first = backfill(catalog, store, plugins, tmp_path, start=start, end=end)
    assert first.exit_code == EXIT_BUDGET
    checkpoint = Checkpoints(tmp_path / "state" / "cp").get("wind_actual_15m")
    assert checkpoint == datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=208)
    stored_after_stop = store.row_count("wind_actual_15m")
    assert stored_after_stop == 208 * 96
    plugin.budget_after = None
    plugin.calls.clear()
    second = backfill(catalog, store, plugins, tmp_path, start=start, end=end)
    assert second.exit_code == EXIT_OK
    assert plugin.calls[0][2] == checkpoint  # resumed exactly where it stopped
    assert store.row_count("wind_actual_15m") == 334 * 96  # no gaps, no duplicates


def test_data_ingestion__backfill_is_idempotent(catalog, store, plugins, plugin, tmp_path):
    backfill(catalog, store, plugins, tmp_path)
    count = store.row_count()
    again = backfill(catalog, store, plugins, tmp_path)
    assert store.row_count() == count and again.outcomes[0].status == "skipped"
    restarted = backfill(catalog, store, plugins, tmp_path, restart=True)
    assert restarted.outcomes[0].status == "ok" and store.row_count() == count


def test_snapshots_of_overwritten_forecasts__backfill_never_fetches_overwritten_history(
    catalog, store, plugins, plugin, tmp_path
):
    report = backfill(catalog, store, plugins, tmp_path, keys=["wind_fcst_fg_rt"])
    assert report.outcomes[0].status == "skipped" and "only snapshots" in report.outcomes[0].detail
    assert plugin.calls == []


def test_data_ingestion__backfill_respects_catalogue_start_and_from_date(
    catalog, store, plugins, plugin, tmp_path
):
    backfill(catalog, store, plugins, tmp_path, start=date(2020, 1, 1), end=date(2024, 1, 3))
    assert plugin.calls[0][2] == utc(
        2024, 1, 1
    )  # catalogue backfill_start wins over an earlier --from


def test_rate_limits_and_resilience__backfill_failure_of_one_key_continues(
    catalog, store, plugins, plugin, tmp_path
):
    plugin.fail["wind_actual_15m"] = SourceUnavailable("503")
    report = backfill(
        catalog, store, plugins, tmp_path, keys=["wind_actual_15m", "wind_fcst_fg_da"]
    )
    assert [o.status for o in report.outcomes] == ["failed", "ok"]
    assert Checkpoints(tmp_path / "state" / "cp").get("wind_actual_15m") is None


def test_data_ingestion__backfill_reports_missing_source(catalog, store, plugins, tmp_path):
    report = backfill(catalog, store, plugins, tmp_path, keys=["da_price_fi"])
    assert report.outcomes[0].status == "failed" and "ENTSOE_TOKEN" in report.outcomes[0].detail
