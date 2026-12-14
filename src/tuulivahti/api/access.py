"""Data access for the API: read-only queries over the store, nowcast files and vector store.

Purpose: keep every query of the API in one place, so the routes only validate input and shape
output. Nothing here writes to the data directory.
Inputs: project paths (data directory, config), the catalogue, the current time.
Outputs: polars frames and plain dictionaries ready for JSON; time values leave as epoch
milliseconds (UTC) so that charts need no parsing.
Explained in: openspec/changes/m6-demo-prototype/specs/demo-api/spec.md and design D7.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import polars as pl

from tuulivahti.config import (
    AmvConfig,
    BlendConfig,
    IngestConfig,
    LevelsConfig,
    NowcastConfig,
    ProjectPaths,
    SettleConfig,
    load_amv_config,
    load_blend_config,
    load_ingest_config,
    load_levels_config,
    load_nowcast_config,
    load_settle_config,
)
from tuulivahti.data.catalog import Catalog, load_catalog
from tuulivahti.data.store import Store
from tuulivahti.data.vectors import VectorStore
from tuulivahti.engine.amv_gate import run_gate
from tuulivahti.engine.departures import slot_departures, summarise
from tuulivahti.engine.job import read_fits
from tuulivahti.engine.nowcast import MonthFit, build_observations
from tuulivahti.report.quality import build_report
from tuulivahti.settle import SettlementResult, parse_portfolio, run_settlement
from tuulivahti.sources.ecmwf_levels import LevelStore
from tuulivahti.sources.registry import LICENCES

log = logging.getLogger("tuulivahti.api")

MAX_POINTS = 4000
MAX_WINDOW_DAYS = 400
MAX_CHAIN_DAYS = 62
PLAUSIBLE_SPEED = 100.0  # m/s; faster "winds" are retrieval errors
SAVINGS_VARIANTS = ["fg-da", "fg-da+bg-curve", "fg-da+persistence", "fg-da+tv-kf"]


class ApiError(ValueError):
    """A request that cannot be answered as asked (becomes HTTP 400)."""


def query(
    con: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None
) -> pl.DataFrame:
    """Run a query and return a polars frame (times stay timezone-aware UTC)."""
    result = pl.from_arrow(con.sql(sql, params=params or []).to_arrow_table())
    assert isinstance(result, pl.DataFrame)
    return result


def ms(series: pl.Series) -> list[int | None]:
    return series.dt.epoch("ms").to_list()


def columns(frame: pl.DataFrame, time_columns: tuple[str, ...] = ()) -> dict[str, list[Any]]:
    """Column-oriented JSON: datetimes as epoch ms, floats rounded to keep responses small."""
    out: dict[str, list[Any]] = {}
    for name in frame.columns:
        column = frame[name]
        if name in time_columns or isinstance(column.dtype, pl.Datetime):
            out[name] = ms(column)
        elif column.dtype in (pl.Float32, pl.Float64):
            out[name] = [None if v is None or not np.isfinite(v) else round(v, 3) for v in column]
        else:
            out[name] = column.to_list()
    return out


def attribution_for(sources: set[str]) -> list[dict[str, str]]:
    lines = []
    for source in sorted(sources):
        info = LICENCES.get(source)
        if info is not None:
            lines.append(
                {
                    "source": info.source,
                    "licence": info.licence,
                    "attribution": info.attribution,
                    "url": info.url,
                }
            )
    return lines


def _floor_quarter(moment: datetime) -> datetime:
    """Round a timestamp down to the 15-minute grid."""
    return moment.replace(minute=moment.minute - moment.minute % 15, second=0, microsecond=0)


@dataclass
class Access:
    """Read-only access to one project."""

    paths: ProjectPaths
    now: Any = lambda: datetime.now(UTC)  # callable returning an aware datetime
    catalog: Catalog = field(init=False)
    store: Store = field(init=False)
    nowcast_cfg: NowcastConfig = field(init=False)
    blend_cfg: BlendConfig = field(init=False)
    settle_cfg: SettleConfig = field(init=False)
    ingest_cfg: IngestConfig = field(init=False)
    amv_cfg: AmvConfig = field(init=False)
    vectors: VectorStore = field(init=False)
    levels_cfg: LevelsConfig = field(init=False)
    levels: LevelStore = field(init=False)
    _cache: dict[str, tuple[float, Any]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        config = self.paths.config_dir
        self.catalog = load_catalog(config / "catalog.yaml")
        self.store = Store(self.paths.data_dir, self.catalog)
        self.nowcast_cfg = load_nowcast_config(config / "nowcast.yaml")
        self.blend_cfg = load_blend_config(config / "blend.yaml")
        self.settle_cfg = load_settle_config(config / "settle.yaml")
        self.ingest_cfg = load_ingest_config(config / "ingest.yaml")
        self.amv_cfg = load_amv_config(config / "amv.yaml")
        self.vectors = VectorStore(self.paths.data_dir / "amv")
        self.levels_cfg = load_levels_config(config / "levels.yaml")
        self.levels = LevelStore(self.paths.cache_dir / "ecmwf_levels")

    # ------------------------------------------------------------------ plumbing

    @property
    def nowcast_dir(self) -> Path:
        return self.paths.data_dir / "nowcast"

    def cached(self, key: str, ttl_s: float, make: Any) -> Any:
        hit = self._cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < ttl_s:
            return hit[1]
        value = make()
        self._cache[key] = (time.monotonic(), value)
        return value

    def connect(self) -> duckdb.DuckDBPyConnection:
        con = self.store.connect()
        files = sorted((self.nowcast_dir / "forecasts").glob("*.parquet"))
        if files:
            pattern = str(self.nowcast_dir / "forecasts" / "*.parquet").replace("'", "''")
            con.execute(f"CREATE VIEW fc AS SELECT * FROM read_parquet('{pattern}')")
        return con

    def has_forecasts(self) -> bool:
        return any((self.nowcast_dir / "forecasts").glob("*.parquet"))

    def window(
        self, start: datetime | None, end: datetime | None, *, default_days: float
    ) -> tuple[datetime, datetime]:
        end = end or self.now()
        start = start or end - timedelta(days=default_days)
        if start >= end:
            raise ApiError("start must be before end")
        if end - start > timedelta(days=MAX_WINDOW_DAYS):
            raise ApiError(f"window longer than {MAX_WINDOW_DAYS} days")
        return start, end

    # ------------------------------------------------------------------ sources page

    def sources(self) -> dict[str, Any]:
        def build() -> dict[str, Any]:
            now = self.now()
            report = build_report(self.store, self.ingest_cfg, now=now)
            by_key: dict[str, list[Any]] = {}
            for item in report.series:
                by_key.setdefault(item.key, []).append(item)
            series = []
            for entry in self.catalog:
                parts = by_key.get(entry.key, [])
                rows = sum(p.rows for p in parts)
                first = min((p.first_start for p in parts if p.first_start), default=None)
                last = max((p.last_end for p in parts if p.last_end), default=None)
                age_s = (now - last).total_seconds() if last else None
                stale = (
                    entry.snapshot is False
                    and not entry.derived
                    and age_s is not None
                    and age_s > 10 * entry.resolution_s
                )
                info = LICENCES.get(entry.source)
                series.append(
                    {
                        "key": entry.key,
                        "source": entry.source,
                        "unit": entry.unit,
                        "resolution_s": entry.resolution_s,
                        "forecast": entry.forecast,
                        "snapshot": entry.snapshot,
                        "derived": entry.derived,
                        "description": entry.description,
                        "entities": len(parts),
                        "rows": rows,
                        "first_utc": first.isoformat() if first else None,
                        "last_utc": last.isoformat() if last else None,
                        "age_minutes": None if age_s is None else round(age_s / 60.0, 1),
                        "status": "empty" if not parts else "stale" if stale else "ok",
                        "gap_count": sum(p.gap_count for p in parts),
                        "intervals_present": sum(p.intervals_present for p in parts),
                        "intervals_expected": sum(p.intervals_expected for p in parts),
                        "licence": info.licence if info else None,
                    }
                )
            return {
                "generated_utc": now.isoformat(),
                "series": series,
                "datasets": self.datasets(),
                "attribution": attribution_for({s["source"] for s in series if s["rows"]}),
            }

        return self.cached("sources", 120.0, build)

    def datasets(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        slots = sorted(self.vectors.root.glob("*/*.parquet")) if self.vectors.root.is_dir() else []
        if slots:
            out.append(
                {
                    "name": "amv_vectors",
                    "description": "Meteosat-12 atmospheric motion vectors at native resolution",
                    "slots": len(slots),
                    "first_utc": _slot_time(slots[0]),
                    "last_utc": _slot_time(slots[-1]),
                }
            )
        if self.has_forecasts():
            con = self.connect()
            row = con.execute(
                "SELECT count(*), min(issued_at_utc), max(issued_at_utc), "
                "max(issued_at_utc) FILTER (WHERE NOT replay), "
                "min(issued_at_utc) FILTER (WHERE replay), "
                "max(issued_at_utc) FILTER (WHERE replay) "
                "FROM fc"
            ).fetchone()
            con.close()
            assert row is not None
            out.append(
                {
                    "name": "nowcast",
                    "description": "TV-KF nowcast, all leads, P10/P50/P90 and baselines",
                    "rows": row[0],
                    "first_utc": _iso(row[1]),
                    "last_utc": _iso(row[2]),
                    "last_live_utc": _iso(row[3]),
                    "replay_first_utc": _iso(row[4]),
                    "replay_last_utc": _iso(row[5]),
                }
            )
        return out

    def request_budget(self) -> dict[str, Any]:
        """Requests made in the last 24 h by this machine, from the rate limiters' state files."""
        now = self.now().timestamp()
        out = []
        for path in sorted((self.paths.data_dir / "state").glob("*_ratelimit.json")):
            try:
                stamps = [float(t) for t in json.loads(path.read_text())]
            except (OSError, ValueError, TypeError):
                continue
            recent = [t for t in stamps if 0 <= now - t < 86400]
            out.append(
                {
                    "source": path.name.removesuffix("_ratelimit.json"),
                    "used_last_24h": len(recent),
                    "last_request_utc": (
                        datetime.fromtimestamp(max(recent), UTC).isoformat() if recent else None
                    ),
                }
            )
        return {
            "limiters": out,
            "note": "counts requests made from this machine; the collector VM keeps its own "
            "counters",
        }

    # ------------------------------------------------------------------ series

    def series(
        self,
        key: str,
        start: datetime,
        end: datetime,
        *,
        entity: str | None,
        as_of: datetime | None,
        max_points: int,
    ) -> dict[str, Any]:
        try:
            entry = self.catalog.get(key)
        except KeyError as exc:
            raise LookupError(str(exc)) from None
        con = self.connect()
        sql = (
            "SELECT entity_id, ts_start_utc, ts_end_utc, value, issued_at_utc FROM series "
            "WHERE key = ? AND ts_start_utc >= ? AND ts_start_utc < ?"
        )
        params: list[Any] = [key, start, end]
        if entity:
            sql += " AND entity_id = ?"
            params.append(entity)
        if as_of is not None:
            if entry.forecast:
                sql += " AND issued_at_utc <= ?"
            else:
                sql += " AND ts_end_utc <= ?"
            params.append(as_of)
        frame = query(con, sql, params)
        con.close()
        if entry.forecast and not frame.is_empty():
            frame = (
                frame.sort("issued_at_utc")
                .group_by("entity_id", "ts_start_utc", maintain_order=True)
                .agg(
                    pl.col("ts_end_utc").last(),
                    pl.col("value").last(),
                    pl.col("issued_at_utc").last(),
                )
            )
        entities = sorted(frame["entity_id"].unique().to_list()) if not frame.is_empty() else []
        result: dict[str, Any] = {
            "key": key,
            "unit": entry.unit,
            "resolution_s": entry.resolution_s,
            "forecast": entry.forecast,
            "as_of_utc": as_of.isoformat() if as_of else None,
            "entities": entities,
            "series": {},
            "attribution": attribution_for({entry.source}),
        }
        for name in entities:
            part = frame.filter(pl.col("entity_id") == name).sort("ts_start_utc")
            result["series"][name] = _downsample(part, max_points)
        return result

    # ------------------------------------------------------------------ nowcast

    def forecast(
        self,
        start: datetime,
        end: datetime,
        *,
        as_of: datetime,
        min_lead: int,
        max_lead: int,
    ) -> dict[str, Any]:
        if not self.has_forecasts():
            return {"count": 0, "forecasts": {}, "note": "no nowcast stored yet", "attribution": []}
        con = self.connect()
        frame = query(
            con,
            "SELECT target_start_utc, issued_at_utc, lead_min, p10_mw, p50_mw, p90_mw, "
            "bg_curve_mw, persistence_mw, capacity_mw, replay FROM fc "
            "WHERE target_start_utc >= ? AND target_start_utc < ? AND issued_at_utc <= ? "
            "AND lead_min BETWEEN ? AND ? "
            "QUALIFY row_number() OVER (PARTITION BY target_start_utc "
            "ORDER BY issued_at_utc DESC) = 1 "
            "ORDER BY target_start_utc",
            [start, end, as_of, min_lead, max_lead],
        )
        con.close()
        return {
            "as_of_utc": as_of.isoformat(),
            "count": frame.height,
            "forecasts": columns(frame),
            "contains_replay": bool(frame["replay"].any()) if frame.height else False,
            "attribution": attribution_for({"fingrid", "ecmwf"}),
        }

    def nowcast_range(self) -> dict[str, Any]:
        """First and last forecast target and issue time (cheap; used to set default periods)."""
        if not self.has_forecasts():
            return {"available": False}
        con = self.connect()
        row = con.execute(
            "SELECT min(target_start_utc), max(target_start_utc), min(issued_at_utc), "
            "max(issued_at_utc), bool_or(replay), bool_and(replay) FROM fc"
        ).fetchone()
        con.close()
        assert row is not None
        return {
            "available": True,
            "first_target_utc": _iso(row[0]),
            "last_target_utc": _iso(row[1]),
            "first_issued_utc": _iso(row[2]),
            "last_issued_utc": _iso(row[3]),
            "contains_replay": bool(row[4]),
            "all_replay": bool(row[5]),
        }

    def latest_nowcast(self) -> dict[str, Any]:
        if not self.has_forecasts():
            return {"available": False, "note": "run `vahti nowcast --replay` first"}
        con = self.connect()
        issued = con.execute("SELECT max(issued_at_utc) FROM fc").fetchone()
        assert issued is not None
        frame = query(
            con,
            "SELECT target_start_utc, lead_min, p10_mw, p50_mw, p90_mw, bg_curve_mw, "
            "persistence_mw, w_bg, r, sigma_w, replay FROM fc WHERE issued_at_utc = ? "
            "ORDER BY lead_min",
            [issued[0]],
        )
        first, last = frame["target_start_utc"].min(), frame["target_start_utc"].max()
        day_ahead = query(
            con,
            "SELECT ts_start_utc, last(value ORDER BY issued_at_utc) AS fg_da_mw FROM series "
            "WHERE key = 'wind_fcst_fg_da' AND ts_start_utc BETWEEN ? AND ? AND issued_at_utc <= ? "
            "GROUP BY ts_start_utc ORDER BY ts_start_utc",
            [first, last, issued[0]],
        )
        recent = query(
            con,
            "SELECT ts_start_utc, value FROM series WHERE key = 'wind_actual_15m' "
            "AND ts_start_utc >= ? AND ts_start_utc < ? ORDER BY ts_start_utc",
            [issued[0] - timedelta(hours=12), issued[0] + timedelta(hours=1)],
        )
        con.close()
        fits = read_fits(self.nowcast_dir)
        fit = max(fits, key=lambda f: f.month) if fits else None
        return {
            "available": True,
            "issued_at_utc": issued[0].astimezone(UTC).isoformat(),
            "replay": bool(frame["replay"][0]),
            "forecast": columns(frame),
            "day_ahead": columns(day_ahead),
            "actual_recent": columns(recent),
            "fit": _fit_summary(fit),
            "attribution": attribution_for({"fingrid", "ecmwf"}),
        }

    def compare(
        self, start: datetime, end: datetime, *, lead_min: int, as_of: datetime
    ) -> dict[str, Any]:
        if not self.has_forecasts():
            return {"count": 0, "columns": {}, "note": "no nowcast stored yet"}
        con = self.connect()
        frame = query(
            con,
            "SELECT target_start_utc, issued_at_utc, p10_mw, p50_mw, p90_mw, bg_curve_mw, "
            "persistence_mw, replay FROM fc WHERE lead_min = ? AND target_start_utc >= ? "
            "AND target_start_utc < ? AND issued_at_utc <= ? ORDER BY target_start_utc",
            [lead_min, start, end, as_of],
        )
        actual = query(
            con,
            "SELECT ts_start_utc AS target_start_utc, value AS actual_mw FROM series "
            "WHERE key = 'wind_actual_15m' AND ts_start_utc >= ? AND ts_start_utc < ?",
            [start, end],
        )
        day_ahead = query(
            con,
            "SELECT ts_start_utc AS target_start_utc, "
            "last(value ORDER BY issued_at_utc) AS fg_da_mw "
            "FROM series WHERE key = 'wind_fcst_fg_da' AND ts_start_utc >= ? AND ts_start_utc < ? "
            "AND issued_at_utc <= ? GROUP BY ts_start_utc",
            [start, end, as_of],
        )
        con.close()
        joined = frame.join(actual, on="target_start_utc", how="left").join(
            day_ahead, on="target_start_utc", how="left"
        )
        return {
            "lead_min": lead_min,
            "as_of_utc": as_of.isoformat(),
            "count": joined.height,
            "contains_replay": bool(frame["replay"].any()) if frame.height else False,
            "columns": columns(joined.sort("target_start_utc")),
            "attribution": attribution_for({"fingrid", "ecmwf"}),
        }

    def metrics(self) -> dict[str, Any]:
        path = self.nowcast_dir / "metrics.parquet"
        if not path.is_file():
            return {"available": False, "note": "run `vahti nowcast --replay` first", "rows": []}
        frame = pl.read_parquet(path)
        fits = read_fits(self.nowcast_dir)
        return {
            "available": True,
            "rows": frame.to_dicts(),
            "months": [_fit_summary(f) for f in fits],
            "note": "errors in MW against wind_actual_15m on intervals where every variant exists; "
            "`holdout` is the last months, never tuned on; all rows are replay unless stated.",
            "attribution": attribution_for({"fingrid", "ecmwf"}),
        }

    def horizon(self, as_of: datetime) -> dict[str, Any]:
        """Horizon combination: per-lead evaluation, weights known at `as_of`, replay and live rows.

        The evaluation covers the whole replay and is not filtered by `as_of`; `as_of` limits the
        weights to months fitted before it and counts only the live rows issued before it.
        """
        directory = self.nowcast_dir / "blend"
        attribution = attribution_for({"ecmwf", "fingrid", "entsoe"})
        if not (directory / "evaluation.parquet").is_file():
            return {
                "available": False,
                "note": "run `vahti blend --replay` and `vahti blend --evaluate` first",
                "attribution": attribution,
            }
        fits = pl.read_parquet(directory / "fits.parquet").filter(pl.col("fit_month") <= as_of)
        issued = (
            pl.read_parquet(directory / "forecasts.parquet", columns=["issued_at_utc", "replay"])
            .filter(pl.col("issued_at_utc") <= as_of)
            .group_by("replay")
            .agg(
                pl.len().alias("rows"),
                pl.col("issued_at_utc").n_unique().alias("cycles"),
                pl.col("issued_at_utc").min().alias("first"),
                pl.col("issued_at_utc").max().alias("last"),
            )
        )
        by_flag = {bool(row["replay"]): row for row in issued.to_dicts()}
        live = by_flag.get(False)
        replay = by_flag.get(True)
        cfg = self.blend_cfg
        return {
            "available": True,
            "as_of_ms": _ms(as_of),
            "evaluation": pl.read_parquet(directory / "evaluation.parquet").to_dicts(),
            "ablation": pl.read_parquet(directory / "ablation.parquet").to_dicts(),
            "recommendation": pl.read_parquet(directory / "recommendation.parquet").to_dicts(),
            "weights": columns(fits, time_columns=("fit_month", "train_from")),
            "labels": {
                "evaluation": "replay",
                "replay_rows": replay["rows"] if replay else 0,
                "live_rows": live["rows"] if live else 0,
                "live_cycles": live["cycles"] if live else 0,
                "live_first_ms": _ms(live["first"]) if live else None,
                "live_last_ms": _ms(live["last"]) if live else None,
            },
            "criterion": {
                "inputs": list(cfg.inputs),
                "leads_min": list(cfg.leads_min),
                "train_months": cfg.train_months,
                "holdout_months": cfg.holdout_months,
                "ridge": cfg.ridge,
                "spread_eur_per_mwh": cfg.criterion_spread_eur_per_mwh,
            },
            "note": "replay: the weights of each month were fitted on the six months before it, "
            "only on targets published before that month; the hold-out months are never used "
            "for choices. Live rows are issued by the running cycle and are shown separately.",
            "attribution": attribution,
        }

    def wind_chain(self, start: datetime, end: datetime) -> dict[str, Any]:
        """Background, effective and corrected wind with production on one 15-minute grid."""
        if end - start > timedelta(days=MAX_CHAIN_DAYS):
            raise ApiError(f"the wind chain is limited to {MAX_CHAIN_DAYS} days")
        fits = read_fits(self.nowcast_dir)
        if not fits or not self.has_forecasts():
            return {"count": 0, "columns": {}, "note": "run `vahti nowcast --replay` first"}
        con = self.connect()
        frame = query(
            con,
            "SELECT target_start_utc, w_bg, r, sigma_w, p50_mw, p10_mw, p90_mw, bg_curve_mw, "
            "replay "
            "FROM fc WHERE lead_min = 15 AND target_start_utc >= ? AND target_start_utc < ? "
            "ORDER BY target_start_utc",
            [start, end],
        )
        actual = query(
            con,
            "SELECT ts_start_utc, resolution_s, value FROM series WHERE key = ? "
            "AND ts_start_utc >= ? AND ts_start_utc < ?",
            [self.nowcast_cfg.observation_key, start, end],
        )
        capacity = query(
            con,
            "SELECT ts_start_utc, value FROM series WHERE key = ? AND ts_start_utc >= ? "
            "AND ts_start_utc < ? ORDER BY ts_start_utc",
            [self.nowcast_cfg.capacity_key, start - timedelta(hours=6), end],
        )
        con.close()
        obs = build_observations(actual, capacity, min_rows=self.nowcast_cfg.min_rows_per_interval)
        if obs.start_s.size == 0:
            return {"count": 0, "columns": {}, "note": "no production data in the window"}
        starts = pl.Series(
            obs.start_s.astype("datetime64[s]").astype("datetime64[us]")
        ).dt.replace_time_zone("UTC")
        w_eff = np.full(obs.share.size, np.nan)
        for index, moment in enumerate(starts):
            fit = _fit_for(fits, moment)
            if fit.curve.invertible(
                obs.share[index : index + 1],
                low=self.nowcast_cfg.invertible_low,
                high=self.nowcast_cfg.invertible_high,
            )[0]:
                w_eff[index] = float(fit.curve.invert(obs.share[index]))
        table = pl.DataFrame(
            {"target_start_utc": starts, "actual_mw": obs.mw, "w_eff": w_eff, "share": obs.share}
        )
        joined = frame.join(table, on="target_start_utc", how="full", coalesce=True).sort(
            "target_start_utc"
        )
        joined = joined.with_columns(
            (pl.col("w_bg") + pl.col("r")).alias("w_hat"),
            (pl.col("w_bg") + pl.col("r") - self.nowcast_cfg.quantile_z * pl.col("sigma_w")).alias(
                "w_lo"
            ),
            (pl.col("w_bg") + pl.col("r") + self.nowcast_cfg.quantile_z * pl.col("sigma_w")).alias(
                "w_hi"
            ),
        )
        return {
            "count": joined.height,
            "contains_replay": bool(frame["replay"].any()) if frame.height else False,
            "columns": columns(joined.drop("replay") if "replay" in joined.columns else joined),
            "note": "effective wind is shown only where production is between "
            f"{self.nowcast_cfg.invertible_low:.0%} and "
            f"{self.nowcast_cfg.invertible_high:.0%} of the curve's plateau; elsewhere it is "
            "missing, not zero. w_hat is the corrected wind of the 15-minute-ahead forecast.",
            "attribution": attribution_for({"fingrid", "ecmwf"}),
        }

    def power_curve(self) -> dict[str, Any]:
        fits = read_fits(self.nowcast_dir)
        if not fits:
            return {"available": False}
        fit = max(fits, key=lambda f: f.month)
        return {
            "available": True,
            "month": fit.month.isoformat(),
            "wind_ms": [round(float(x), 3) for x in fit.curve.wind],
            "share": [round(float(x), 4) for x in fit.curve.share],
            "plateau": round(fit.curve.plateau, 4),
            "invertible_low": self.nowcast_cfg.invertible_low,
            "invertible_high": self.nowcast_cfg.invertible_high,
        }

    # ------------------------------------------------------------------ savings

    def savings(
        self,
        start: datetime,
        end: datetime,
        *,
        spreads: list[float],
        lead_minutes: int,
        portfolio: str,
        regime_threshold: float = 10.0,
    ) -> dict[str, Any]:
        # Settlement intervals lie on the 15-minute grid; a window edge with seconds (the default
        # "now") would match no interval and every one would be reported as missing a price.
        start, end = _floor_quarter(start), _floor_quarter(end)
        key = f"savings:{start}:{end}:{spreads}:{lead_minutes}:{portfolio}:{regime_threshold}"

        def build() -> dict[str, Any]:
            results: list[tuple[float, SettlementResult]] = []
            for spread in spreads:
                results.append(
                    (
                        spread,
                        run_settlement(
                            self.store,
                            self.settle_cfg,
                            start=start,
                            end=end,
                            variants=[v for v in SAVINGS_VARIANTS if v in self.settle_cfg.variants],
                            portfolio=parse_portfolio(portfolio),
                            spread=spread,
                            lead_minutes=lead_minutes,
                            require_corrections=True,
                        ),
                    )
                )
            first = results[0][1]
            missing = list(first.empty_inputs)
            daily: dict[str, Any] = {}
            monthly: list[dict[str, Any]] = []
            by_regime: list[dict[str, Any]] = []
            if not first.intervals.is_empty():
                per_day = (
                    first.intervals.with_columns(
                        pl.col("ts_start_utc").dt.truncate("1d").alias("day")
                    )
                    .group_by("variant", "day")
                    .agg(pl.col("cost_eur").sum())
                    .sort("variant", "day")
                )
                for variant in per_day["variant"].unique().to_list():
                    part = per_day.filter(pl.col("variant") == variant)
                    daily[variant] = {
                        "day": ms(part["day"]),
                        "cumulative_cost_eur": [round(v, 2) for v in part["cost_eur"].cum_sum()],
                    }
                per_month = (
                    first.intervals.with_columns(
                        pl.col("ts_start_utc").dt.strftime("%Y-%m").alias("month")
                    )
                    .group_by("variant", "month")
                    .agg(
                        pl.col("cost_eur").sum(),
                        pl.col("delta_mwh").abs().sum().alias("imbalance_mwh"),
                    )
                    .sort("month", "variant")
                )
                monthly = per_month.to_dicts()
                gap = pl.col("p_imb") - pl.col("p_da")
                regime = (
                    pl.when(gap > regime_threshold)
                    .then(pl.lit("imbalance price above day-ahead"))
                    .when(gap < -regime_threshold)
                    .then(pl.lit("imbalance price below day-ahead"))
                    .otherwise(pl.lit("close to day-ahead"))
                )
                regimes = (
                    first.intervals.with_columns(regime.alias("regime"))
                    .group_by("variant", "regime")
                    .agg(
                        pl.len().alias("intervals"),
                        pl.col("cost_eur").sum(),
                        pl.col("delta_mwh").abs().sum().alias("imbalance_mwh"),
                    )
                    .sort("regime", "variant")
                )
                by_regime = regimes.to_dicts()
            return {
                "start_utc": start.isoformat(),
                "end_utc": end.isoformat(),
                "assumptions": {
                    "fee_eur_per_mwh": self.settle_cfg.fee_eur_per_mwh,
                    "spreads_eur_per_mwh": spreads,
                    "lead_time_minutes": lead_minutes,
                    "regime_threshold_eur_per_mwh": regime_threshold,
                    "portfolio": first.portfolio,
                    "note": "hypothetical: a national portfolio that trades corrections at the "
                    "day-ahead price plus or minus the spread; intraday prices are not open data",
                },
                "missing_inputs": missing,
                "intervals_total": first.intervals_total,
                "excluded": first.excluded,
                "by_spread": [
                    {"spread_eur_per_mwh": spread, "summary": result.summary.to_dicts()}
                    for spread, result in results
                ],
                "daily": daily,
                "monthly": monthly,
                "by_regime": by_regime,
                "replay_note": "nowcast variants are replay results (the filter was run over the "
                "archive with parameters fitted only on earlier data), not live results",
                "attribution": attribution_for({"fingrid", "entsoe", "ecmwf"}),
            }

        return self.cached(key, 600.0, build)

    # ------------------------------------------------------------------ satellite

    def satellite_coverage(self, start: datetime, end: datetime) -> dict[str, Any]:
        con = self.connect()
        frame = query(
            con,
            "SELECT key, entity_id, ts_start_utc, value FROM series WHERE key IN "
            "('amv_count_low', 'amv_count_mid') AND ts_start_utc >= ? AND ts_start_utc < ? "
            "ORDER BY ts_start_utc",
            [start, end],
        )
        con.close()
        if frame.is_empty():
            return {"count": 0, "series": {}, "note": "no AMV counts stored"}
        hourly = (
            frame.with_columns(pl.col("ts_start_utc").dt.truncate("1h").alias("hour"))
            .group_by("key", "entity_id", "hour")
            .agg(pl.col("value").mean().alias("mean_per_slot"))
            .sort("hour")
        )
        out: dict[str, Any] = {}
        for (key, entity), part in hourly.group_by(["key", "entity_id"], maintain_order=True):
            out[f"{key}:{entity}"] = {
                "t": ms(part["hour"]),
                "mean_per_slot": part["mean_per_slot"].round(2).to_list(),
            }
        return {
            "count": frame.height,
            "series": out,
            "qi_min": self.amv_cfg.qi_min,
            "attribution": attribution_for({"eumetsat"}),
        }

    def satellite_gate(self) -> dict[str, Any]:
        """The coverage gate over all stored counts (cached; the rule of `vahti coverage`)."""

        def build() -> dict[str, Any]:
            con = self.connect()
            try:
                rows = con.execute(
                    "SELECT min(ts_start_utc), max(ts_start_utc) FROM series "
                    "WHERE key IN ('amv_count_low', 'amv_count_mid')"
                ).fetchall()
                bounds = rows[0] if rows else None
                if bounds is None or bounds[0] is None:
                    return {"stored_slots": 0, "go": False, "note": "no AMV counts stored"}
                result = run_gate(
                    con,
                    self.amv_cfg,
                    start=bounds[0].astimezone(UTC),
                    end=bounds[1].astimezone(UTC) + timedelta(minutes=30),
                )
            finally:
                con.close()
            result["attribution"] = attribution_for({"eumetsat"})
            return result

        return self.cached("satellite_gate", 600.0, build)

    def satellite_slots(self, start: datetime, end: datetime) -> list[int]:
        files = sorted(self.vectors.root.glob("*/*.parquet")) if self.vectors.root.is_dir() else []
        times = [datetime.fromisoformat(_slot_time(f)) for f in files]
        return [int(t.timestamp() * 1000) for t in times if start <= t < end]

    def satellite_vectors(self, slot: datetime, *, min_qi: float) -> dict[str, Any]:
        if not self.vectors.has(slot):
            raise LookupError("no vectors stored for that slot")
        frame = self.vectors.read_slot(slot)
        total = frame.height
        finite = (
            pl.col("pressure_hpa").is_finite() & pl.col("u").is_finite() & pl.col("v").is_finite()
        ).fill_null(False)
        quality = (pl.col("qi1").fill_nan(None) >= min_qi).fill_null(False)
        plausible = (pl.col("speed").fill_nan(None) <= PLAUSIBLE_SPEED).fill_null(False)
        accepted = frame.filter(finite & quality & plausible)
        rejected = {
            "missing_pressure_or_wind": int(frame.filter(~finite).height),
            "low_quality_index": int(frame.filter(finite & ~quality).height),
            "implausible_speed": int(frame.filter(finite & quality & ~plausible).height),
        }
        compared, run = slot_departures(
            frame.filter(finite & quality & plausible),
            slot,
            self.levels,
            self.amv_cfg,
            self.levels_cfg,
            {},
            cutoff=frame["ingested_utc"].min() if total else None,
        )
        departure = summarise(compared, self.amv_cfg, self.levels_cfg)
        data = compared.select(
            "lat", "lon", "pressure_hpa", "u", "v", "speed", "qi1", "channel", "model_u", "model_v"
        )
        return {
            "slot_utc": slot.isoformat(),
            "ingested_utc": frame["ingested_utc"][0].isoformat() if total else None,
            "total": total,
            "accepted": accepted.height,
            "compared": int(compared["compared"].sum()) if compared.height else 0,
            "rejected": rejected,
            "min_qi": min_qi,
            "layers_hpa": list(self.amv_cfg.layers_hpa),
            "model_run_utc": run.init.isoformat() if run else None,
            "departure": departure.to_dicts(),
            "departure_min_vectors": self.levels_cfg.min_vectors,
            "vectors": columns(data),
            "boxes": {
                n: {"lat": list(b.lat), "lon": list(b.lon)} for n, b in self.amv_cfg.boxes.items()
            },
            "attribution": attribution_for({"eumetsat", "ecmwf"}),
        }

    def satellite_departures(self, start: datetime, end: datetime) -> dict[str, Any]:
        """Hourly means of the stored departure series (bias and RMS vector difference)."""
        keys = [f"amv_dep_{kind}_{layer}" for kind in ("bias", "rmse") for layer in ("low", "mid")]
        con = self.connect()
        placeholders = ", ".join("?" for _ in keys)
        frame = query(
            con,
            "SELECT key, entity_id, ts_start_utc, value FROM series "
            f"WHERE key IN ({placeholders}) AND ts_start_utc >= ? AND ts_start_utc < ? "
            "ORDER BY ts_start_utc",
            [*keys, start, end],
        )
        con.close()
        if frame.is_empty():
            return {
                "count": 0,
                "series": {},
                "note": "no departures stored; run `vahti departures`",
            }
        hourly = (
            frame.with_columns(pl.col("ts_start_utc").dt.truncate("1h").alias("hour"))
            .group_by("key", "entity_id", "hour")
            .agg(pl.col("value").mean().alias("mean"))
            .sort("hour")
        )
        out: dict[str, Any] = {}
        for (key, entity), part in hourly.group_by(["key", "entity_id"], maintain_order=True):
            out[f"{key.removeprefix('amv_dep_')}:{entity}"] = {
                "t": ms(part["hour"]),
                "mean": part["mean"].round(3).to_list(),
            }
        return {
            "count": frame.height,
            "series": out,
            "min_vectors": self.levels_cfg.min_vectors,
            "note": "departure = vector minus ECMWF at the vector's position, pressure and time, "
            "model run as available when the vectors were published; a box and layer with fewer "
            "vectors than the minimum has no value",
            "attribution": attribution_for({"eumetsat", "ecmwf"}),
        }


def _iso(value: Any) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _ms(value: datetime) -> int:
    """Epoch milliseconds of an aware datetime, the time form used in API responses."""
    return int(value.astimezone(UTC).timestamp() * 1000)


def _slot_time(path: Path) -> str:
    return datetime.strptime(path.stem, "%Y%m%dT%H%M").replace(tzinfo=UTC).isoformat()


def _fit_summary(fit: MonthFit | None) -> dict[str, Any] | None:
    if fit is None:
        return None
    return {
        "month": fit.month.isoformat(),
        "tau_min": fit.tau_s / 60.0,
        "sigma_y": fit.sigma_y,
        "sigma_clim_ms": round(fit.sigma_clim, 3),
        "train_pairs": fit.train_pairs,
        "plateau_share": round(fit.curve.plateau, 4),
        "tune_mae_share": {k: round(v, 5) for k, v in fit.tune_mae.items()},
        "tune_mae_background_share": round(fit.tune_mae_background, 5),
    }


def _fit_for(fits: list[MonthFit], moment: datetime) -> MonthFit:
    month = datetime(moment.year, moment.month, 1, tzinfo=UTC).date()
    eligible = [f for f in fits if f.month <= month]
    return max(eligible, key=lambda f: f.month) if eligible else min(fits, key=lambda f: f.month)


def _downsample(part: pl.DataFrame, max_points: int) -> dict[str, Any]:
    if part.height > max_points:
        stride = int(np.ceil(part.height / max_points))
        part = (
            part.with_columns((pl.int_range(pl.len()) // stride).alias("_bucket"))
            .group_by("_bucket", maintain_order=True)
            .agg(pl.col("ts_start_utc").first(), pl.col("value").mean())
        )
    return {
        "t": ms(part["ts_start_utc"]),
        "v": [None if v is None or not np.isfinite(v) else round(v, 3) for v in part["value"]],
        "points": part.height,
    }


__all__ = ["Access", "ApiError", "MAX_POINTS", "SAVINGS_VARIANTS"]
