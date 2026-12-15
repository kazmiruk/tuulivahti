"""Operations: `vahti update` (every few minutes) and `vahti backfill` (resumable history).

Purpose: keep the store current and fill history without ever stopping on one bad series. A
failure of one key (HTTP errors after 5 attempts, rejected rows, a source without credentials) is
reported while the other keys continue; a spent request budget stops only the source it belongs to
and the run exits with a distinct code.
Inputs: catalogue, store, source plugins, ingest settings (`config/ingest.yaml`), state directory
(`data/state/`), the current time.
Outputs: `RunReport` (one `Outcome` per key, exit code) and updated store, per-key "last fetch"
state and backfill checkpoints.

Update rules: a snapshot key is fetched as a new snapshot whenever its native resolution has
elapsed (minus a tolerance), other keys re-fetch `[min(newest stored, now) - overlap, now +
future)`; no key is asked more often than `min_interval_s`, so running every 5 minutes costs about
2 000 requests a day instead of 7 000. Backfill walks whole-day windows from the later of `--from`,
the catalogue's `backfill_start` and the checkpoint, and never touches snapshot keys.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 2) and
design.md (D5).
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from tuulivahti.config import IngestConfig
from tuulivahti.data.catalog import Catalog, CatalogEntry
from tuulivahti.data.events import EventStore, EventStoreError
from tuulivahti.data.store import Store, StoreError
from tuulivahti.sources.base import (
    AuthenticationError,
    BudgetExhausted,
    SnapshotOnly,
    SourceError,
    SourcePlugin,
    chunk_windows,
)
from tuulivahti.sources.checkpoint import Checkpoints
from tuulivahti.sources.registry import Plugins

log = logging.getLogger("tuulivahti.ops")

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_BUDGET = 0, 1, 2, 3


# ---------------------------------------------------------------------- state


class UpdateState:
    """When each key was last fetched successfully (JSON file under `data/state/`)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        try:
            raw = json.loads(self.path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            raw = {}
        self._last: dict[str, datetime] = {k: datetime.fromisoformat(v) for k, v in raw.items()}

    def last_success(self, key: str) -> datetime | None:
        return self._last.get(key)

    def mark(self, key: str, when: datetime) -> None:
        self._last[key] = when.astimezone(UTC)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps({k: v.isoformat() for k, v in sorted(self._last.items())}))
        os.replace(tmp, self.path)


# ---------------------------------------------------------------------- reporting


@dataclass
class Outcome:
    key: str
    status: str  # ok | not_due | failed | budget | skipped
    rows: int = 0
    inserted: int = 0
    rejected: int = 0
    detail: str = ""


@dataclass
class RunReport:
    outcomes: list[Outcome] = field(default_factory=list)
    unavailable: dict[str, str] = field(default_factory=dict)  # source -> reason

    def count(self, status: str) -> int:
        return sum(1 for o in self.outcomes if o.status == status)

    @property
    def exit_code(self) -> int:
        if self.count("failed"):
            return EXIT_FAILED
        if self.count("budget"):
            return EXIT_BUDGET
        return EXIT_OK

    def lines(self) -> list[str]:
        out = []
        for o in self.outcomes:
            if o.status == "ok":
                text = f"rows={o.rows} inserted={o.inserted} rejected={o.rejected}"
            else:
                text = o.detail
            out.append(f"{o.status:<8} {o.key:<28} {text}".rstrip())
        out.append(
            "summary: "
            + " ".join(
                f"{s}={self.count(s)}" for s in ("ok", "not_due", "skipped", "failed", "budget")
            )
        )
        return out


# ---------------------------------------------------------------------- update


def _as_utc_midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _is_due(entry: CatalogEntry, last: datetime | None, now: datetime, cfg: IngestConfig) -> bool:
    if last is None:
        return True
    cadence = max(cfg.min_interval_s, entry.resolution_s - cfg.cadence_tolerance_s)
    return (now - last).total_seconds() >= cadence


def _select(catalog: Catalog, keys: Iterable[str] | None) -> list[CatalogEntry]:
    if not keys:
        return [entry for entry in catalog if not entry.derived]
    wanted = list(keys)
    return [catalog.get(k) for k in wanted]  # raises KeyError naming unknown keys


def _ingest_events(event_store: EventStore, frame, outcome: Outcome) -> None:
    result = event_store.upsert(frame)
    outcome.rows, outcome.inserted, outcome.rejected = (
        result.rows_in,
        result.inserted,
        result.rejected_total,
    )


def _ingest(
    store: Store,
    frame,
    outcome: Outcome,
    *,
    entry: CatalogEntry | None = None,
    now: datetime | None = None,
) -> None:
    if entry is not None and entry.source == "esett":
        from tuulivahti.sources.esett import apply_esett_versions

        frame = apply_esett_versions(store, frame, now or datetime.now(UTC))
    result = store.upsert(frame)
    outcome.rows, outcome.inserted, outcome.rejected = (
        result.rows_in,
        result.inserted,
        result.rejected_total,
    )


def run_update(
    catalog: Catalog,
    store: Store,
    event_store: EventStore,
    plugins: Plugins,
    state: UpdateState,
    cfg: IngestConfig,
    *,
    now: datetime,
    keys: Iterable[str] | None = None,
    force: bool = False,
) -> RunReport:
    """Update every due series; one failing key never stops the others."""
    report = RunReport(unavailable=dict(plugins.unavailable))
    stopped: dict[str, str] = {}  # source -> why its remaining keys are skipped this run
    for entry in _select(catalog, keys):
        outcome = Outcome(entry.key, "ok")
        report.outcomes.append(outcome)
        plugin: SourcePlugin | None = plugins.available.get(entry.source)
        if plugin is None:
            outcome.status = "failed"
            outcome.detail = f"source unavailable: {plugins.unavailable.get(entry.source, '?')}"
            continue
        if entry.source in stopped:
            outcome.status, outcome.detail = "budget", stopped[entry.source]
            continue
        if entry.not_as_of:
            outcome.status = "skipped"
            outcome.detail = "not_as_of series: run backfill only"
            continue
        if not force and not _is_due(entry, state.last_success(entry.key), now, cfg):
            outcome.status = "not_due"
            continue
        try:
            if entry.event:
                fetch_events = getattr(plugin, "fetch_events", None)
                if fetch_events is None:
                    raise SourceError(f"source {entry.source!r} has no event fetch for {entry.key}")
                latest_pub = event_store.latest_published(entry.key)
                if latest_pub is not None:
                    start = latest_pub - timedelta(hours=cfg.update_overlap_hours)
                    by_update = True
                else:
                    start = _as_utc_midnight(entry.backfill_start)
                    by_update = False
                frame = fetch_events(
                    entry.key, start, now, by_update_time=by_update
                )
                _ingest_events(event_store, frame, outcome)
            elif entry.snapshot:
                frame = plugin.snapshot(entry.key)
                _ingest(store, frame, outcome, entry=entry, now=now)
            else:
                latest = store.latest_ts_start(entry.key)
                base = min(latest, now) if latest else now
                start = base - timedelta(hours=cfg.update_overlap_hours)
                start = max(start, _as_utc_midnight(entry.backfill_start))
                frame = plugin.fetch(entry.key, start, now + timedelta(hours=cfg.future_hours))
                _ingest(store, frame, outcome, entry=entry, now=now)
            state.mark(entry.key, now)
            if outcome.rejected:
                outcome.detail = f"{outcome.rejected} row(s) rejected, see log"
            log.info(
                "update key=%s rows=%d inserted=%d rejected=%d",
                entry.key,
                outcome.rows,
                outcome.inserted,
                outcome.rejected,
            )
        except BudgetExhausted as exc:
            outcome.status, outcome.detail = "budget", str(exc)
            stopped[entry.source] = str(exc)
            log.warning("update key=%s stopped: %s", entry.key, exc)
        except AuthenticationError as exc:
            outcome.status, outcome.detail = "failed", str(exc)
            stopped[entry.source] = f"skipped after authentication failure: {exc}"
            log.error("update key=%s authentication failed: %s", entry.key, exc)
        except (SourceError, StoreError, EventStoreError, ValueError) as exc:
            outcome.status, outcome.detail = "failed", f"{type(exc).__name__}: {exc}"
            log.error("update key=%s failed: %s", entry.key, exc)
        except Exception as exc:  # a collector must survive surprises and report them
            outcome.status, outcome.detail = "failed", f"unexpected {type(exc).__name__}: {exc}"
            log.exception("update key=%s crashed", entry.key)
    return report


# ---------------------------------------------------------------------- backfill


def run_backfill(
    catalog: Catalog,
    store: Store,
    event_store: EventStore,
    plugins: Plugins,
    checkpoints: Checkpoints,
    *,
    start: date,
    end: date | None,
    now: datetime,
    keys: Iterable[str] | None = None,
    restart: bool = False,
) -> RunReport:
    """Fetch history chunk by chunk, saving a checkpoint after every stored chunk."""
    report = RunReport(unavailable=dict(plugins.unavailable))
    stopped: dict[str, str] = {}
    stop_time = _as_utc_midnight(end) if end else now
    for entry in _select(catalog, keys):
        outcome = Outcome(entry.key, "ok")
        report.outcomes.append(outcome)
        if entry.snapshot and not entry.event:
            outcome.status = "skipped"
            outcome.detail = (
                "overwritten forecast: only snapshots are as-of safe (run `vahti update`)"
            )
            continue
        plugin = plugins.available.get(entry.source)
        if plugin is None:
            outcome.status = "failed"
            outcome.detail = f"source unavailable: {plugins.unavailable.get(entry.source, '?')}"
            continue
        if entry.source in stopped:
            outcome.status, outcome.detail = "budget", stopped[entry.source]
            continue
        if restart:
            checkpoints.clear(entry.key)
        begin = max(_as_utc_midnight(start), _as_utc_midnight(entry.backfill_start))
        resume = checkpoints.get(entry.key)
        if resume is not None:
            begin = max(begin, resume)
        if begin >= stop_time:
            outcome.status, outcome.detail = "skipped", "already complete up to the requested end"
            continue
        try:
            fetch_events = getattr(plugin, "fetch_events", None)
            for window_start, window_end in chunk_windows(entry, begin, stop_time):
                chunk = Outcome(entry.key, "ok")
                if entry.event:
                    if fetch_events is None:
                        raise SourceError(
                            f"source {entry.source!r} has no event fetch for {entry.key}"
                        )
                    frame = fetch_events(
                        entry.key, window_start, window_end, by_update_time=False
                    )
                    _ingest_events(event_store, frame, chunk)
                else:
                    frame = plugin.fetch(entry.key, window_start, window_end)
                    _ingest(store, frame, chunk, entry=entry, now=now)
                outcome.rows += chunk.rows
                outcome.inserted += chunk.inserted
                outcome.rejected += chunk.rejected
                checkpoints.set(entry.key, window_end)
                log.info(
                    "backfill key=%s window=%s..%s rows=%d inserted=%d",
                    entry.key,
                    window_start.date(),
                    window_end.date(),
                    chunk.rows,
                    chunk.inserted,
                )
        except BudgetExhausted as exc:
            outcome.status = "budget"
            done = checkpoints.get(entry.key)
            outcome.detail = (
                f"{exc}; resume from {done.date() if done else begin.date()} on the next run"
            )
            stopped[entry.source] = outcome.detail
            log.warning("backfill key=%s stopped: %s", entry.key, outcome.detail)
        except SnapshotOnly as exc:  # pragma: no cover - guarded above, kept as a safety net
            outcome.status, outcome.detail = "skipped", str(exc)
        except AuthenticationError as exc:
            outcome.status, outcome.detail = "failed", str(exc)
            stopped[entry.source] = f"skipped after authentication failure: {exc}"
        except (SourceError, StoreError, EventStoreError, ValueError) as exc:
            outcome.status, outcome.detail = "failed", f"{type(exc).__name__}: {exc}"
            log.error("backfill key=%s failed: %s", entry.key, exc)
        except Exception as exc:
            outcome.status, outcome.detail = "failed", f"unexpected {type(exc).__name__}: {exc}"
            log.exception("backfill key=%s crashed", entry.key)
    return report
