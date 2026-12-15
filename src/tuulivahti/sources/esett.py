"""eSett Open Data: imbalance volumes, aggregated production, fee history (M1).

Purpose: ingest Finnish settlement context from the public REST API (CC0). Values can be revised
after first publication; revisions are stored as separate rows with ``quality_flag`` preliminary
or final and distinct ``issued_at_utc`` (as-of semantics match forecasts).
Inputs: ``config/esett.yaml``, catalogue ``source_id`` (endpoint and field), optional limiter.
Outputs: canonical frames; call ``apply_esett_versions`` before upsert (see ``ops.py``).
Reference: openspec/changes/m1-weather-and-fleet/explainer.md; docs/sources.md (eSett).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl

from tuulivahti.config import EsettConfig
from tuulivahti.data.catalog import Catalog, CatalogEntry
from tuulivahti.data.schema import SERIES_SCHEMA, empty_frame, normalize_frame
from tuulivahti.data.store import Store
from tuulivahti.sources.base import LicenceInfo, SourceError, SourceUnavailable
from tuulivahti.sources.ratelimit import RateLimiter

log = logging.getLogger("tuulivahti.esett")

API_BASE = "https://api.opendata.esett.com"
RESOLUTION_S = 900  # 15 min since 2022-05-22 per docs/sources.md
DAILY_LIMIT = 50_000
FIELDS_EXP13 = frozenset({"imbalance", "imbalancePurchase", "imbalanceSales"})
FIELDS_EXP16 = frozenset(
    {
        "wind",
        "windOffshore",
        "total",
        "hydro",
        "nuclear",
        "thermal",
        "solar",
        "other",
        "energyStorage",
    }
)
FEE_PREFIX = "EXP05:"


def esett_limiter(state_dir: Path, *, min_interval_s: float = 0.5) -> RateLimiter:
    return RateLimiter(
        Path(state_dir) / "esett_ratelimit.json",
        min_interval_s=min_interval_s,
        daily_limit=DAILY_LIMIT,
        stop_fraction=0.95,
    )


def parse_api_ts(text: str) -> datetime:
    """Parse eSett ``timestampUTC`` (e.g. ``2024-12-01T00:00:00Z``)."""
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def _iso_param(moment: datetime) -> str:
    ms = int(moment.microsecond / 1000)
    return moment.astimezone(UTC).strftime(f"%Y-%m-%dT%H:%M:%S.{ms:03d}Z")


def parse_imbalance_rows(
    payload: list[dict[str, object]],
    *,
    entry: CatalogEntry,
    field: str,
    entity_id: str,
    ingested_at: datetime,
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for row in payload:
        raw_ts = row.get("timestampUTC")
        if not isinstance(raw_ts, str):
            continue
        value = row.get(field)
        if value is None:
            continue
        ts = parse_api_ts(raw_ts)
        records.append(
            {
                "key": entry.key,
                "entity_id": entity_id,
                "ts_start_utc": ts,
                "ts_end_utc": ts + timedelta(seconds=RESOLUTION_S),
                "value": float(value),  # type: ignore[arg-type]
                "unit": entry.unit,
                "resolution_s": RESOLUTION_S,
                "issued_at_utc": None,
                "source": "esett",
                "source_id": entry.source_id,
                "quality_flag": None,
                "ingested_at_utc": ingested_at,
            }
        )
    return records


def expand_fee_steps(
    periods: list[dict[str, object]],
    *,
    entry: CatalogEntry,
    entity_id: str,
    start: datetime,
    end: datetime,
    ingested_at: datetime,
) -> list[dict[str, object]]:
    """Turn fee validity steps into 15-minute rows covering ``[start, end)``."""
    steps: list[tuple[datetime, float]] = []
    for row in sorted(periods, key=lambda r: str(r.get("timestampUTC", ""))):
        raw_ts = row.get("timestampUTC")
        value = row.get("value")
        if not isinstance(raw_ts, str) or value is None:
            continue
        steps.append((parse_api_ts(raw_ts), float(value)))  # type: ignore[arg-type]
    if not steps:
        return []
    records: list[dict[str, object]] = []
    slot = start.astimezone(UTC)
    stop = end.astimezone(UTC)
    while slot < stop:
        val: float | None = None
        for valid_from, fee in reversed(steps):
            if slot >= valid_from:
                val = fee
                break
        if val is not None:
            records.append(
                {
                    "key": entry.key,
                    "entity_id": entity_id,
                    "ts_start_utc": slot,
                    "ts_end_utc": slot + timedelta(seconds=RESOLUTION_S),
                    "value": val,
                    "unit": entry.unit,
                    "resolution_s": RESOLUTION_S,
                    "issued_at_utc": None,
                    "source": "esett",
                    "source_id": entry.source_id,
                    "quality_flag": None,
                    "ingested_at_utc": ingested_at,
                }
            )
        slot += timedelta(seconds=RESOLUTION_S)
    return records


def apply_esett_versions(store: Store, frame: pl.DataFrame, now: datetime) -> pl.DataFrame:
    """Stamp ``issued_at_utc`` and ``quality_flag``; keep preliminary rows when values revise."""
    if frame.is_empty():
        return frame
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now = now.astimezone(UTC)
    keys = frame["key"].unique().to_list()
    ts_min = frame["ts_start_utc"].min()
    ts_max = frame["ts_start_utc"].max()
    existing_parts: list[pl.DataFrame] = []
    with store.connect() as con:
        for key in keys:
            tbl = pl.from_arrow(
                con.sql(
                    """
                    SELECT * FROM series
                    WHERE key = $key
                      AND ts_start_utc >= $ts_min
                      AND ts_start_utc <= $ts_max
                    """,
                    params={"key": key, "ts_min": ts_min, "ts_max": ts_max},
                ).to_arrow_table()
            )
            if tbl.height:
                existing_parts.append(tbl)
    existing = pl.concat(existing_parts) if existing_parts else empty_frame()
    latest: dict[tuple[str, str, datetime], tuple[float, str | None, datetime]] = {}
    if existing.height:
        sorted_ex = existing.sort("issued_at_utc", nulls_last=True)
        for row in sorted_ex.iter_rows(named=True):
            ident = (row["key"], row["entity_id"], row["ts_start_utc"])
            latest[ident] = (row["value"], row["quality_flag"], row["issued_at_utc"])
    out: list[dict[str, object]] = []
    for row in frame.iter_rows(named=True):
        ident = (row["key"], row["entity_id"], row["ts_start_utc"])
        value = float(row["value"])
        prev = latest.get(ident)
        if prev is not None and prev[0] == value:
            continue
        flag = "preliminary" if prev is None else "final"
        issued = now
        if prev is not None and prev[1] == "final" and prev[0] != value:
            flag = "final"
        out.append(
            {
                **row,
                "issued_at_utc": issued,
                "quality_flag": flag,
                "ingested_at_utc": now,
            }
        )
        latest[ident] = (value, flag, issued)
    if not out:
        return normalize_frame(pl.DataFrame(schema=SERIES_SCHEMA))
    return normalize_frame(pl.DataFrame(out, schema=SERIES_SCHEMA))


@dataclass(frozen=True)
class SeriesRoute:
    path: str
    field: str | None = None
    fee_code: str | None = None


def _route(source_id: str, fees: Mapping[str, str]) -> SeriesRoute:
    if source_id.startswith(FEE_PREFIX):
        code = source_id.removeprefix(FEE_PREFIX)
        return SeriesRoute(path="/EXP05/History", fee_code=code)
    if source_id.startswith("EXP13:"):
        field = source_id.removeprefix("EXP13:")
        if field not in FIELDS_EXP13:
            raise SourceError(f"unknown EXP13 field {field!r}")
        return SeriesRoute(path="/EXP13/ImbalancePowerVolume", field=field)
    if source_id.startswith("EXP16:"):
        field = source_id.removeprefix("EXP16:")
        if field not in FIELDS_EXP16:
            raise SourceError(f"unknown EXP16 field {field!r}")
        return SeriesRoute(path="/EXP16/Volumes", field=field)
    if source_id in fees.values():
        return SeriesRoute(path="/EXP05/History", fee_code=source_id)
    raise SourceError(f"unsupported eSett source_id {source_id!r}")


ESETT_LICENCE = LicenceInfo(
    source="esett",
    licence="CC0-1.0",
    url="https://opendata.esett.com/terms",
    attribution="eSett Open Data",
    notes="No API key; 15-minute volumes since 2022-05-22.",
)


class EsettClient:
    def __init__(
        self,
        config: EsettConfig,
        limiter: RateLimiter,
        *,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.limiter = limiter
        self._http = http or httpx.Client(timeout=120)
        self._sleep = sleep

    def get_json(
        self, path: str, params: Mapping[str, str | Iterable[str]]
    ) -> list[dict[str, object]]:
        delay = 2.0
        for attempt in range(1, 6):
            self.limiter.acquire()
            try:
                response = self._http.get(API_BASE + path, params=dict(params))
            except httpx.TransportError as exc:
                reason = str(exc)
            else:
                if response.status_code == 200:
                    if not response.content:
                        return []
                    data = response.json()
                    if isinstance(data, list):
                        return data
                    raise SourceError(
                        f"eSett {path}: expected JSON array, got {type(data).__name__}"
                    )
                if response.status_code == 204:
                    return []
                reason = f"HTTP {response.status_code}"
            if attempt == 5:
                raise SourceUnavailable(f"eSett {path}: {reason}")
            log.warning("eSett retry in %.0f s (%s)", delay, reason)
            self._sleep(delay)
            delay = min(delay * 2, 30.0)
        return []


class EsettPlugin:
    name = "esett"

    def __init__(
        self,
        catalog: Catalog,
        client: EsettClient,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.catalog = catalog
        self.client = client
        self._clock = clock

    def _entry(self, key: str) -> CatalogEntry:
        entry = self.catalog.get(key)
        if entry.source != self.name:
            raise SourceError(f"series {key!r} belongs to source {entry.source!r}, not esett")
        return entry

    def fetch(self, key: str, start: datetime, end: datetime) -> pl.DataFrame:
        entry = self._entry(key)
        if entry.snapshot:
            raise SourceError(f"{key} is not a snapshot series")
        fetched_at = self._clock()
        route = _route(entry.source_id, self.client.config.fees)
        entity = self.client.config.entity_id
        mba = self.client.config.mba
        params: dict[str, str | list[str]] = {
            "start": _iso_param(start),
            "end": _iso_param(end),
            "mba": [mba],
        }
        if route.fee_code is not None:
            fee_rows = self.client.get_json(
                route.path, {"country": "FI", "fee": route.fee_code}
            )
            raw = expand_fee_steps(
                fee_rows,
                entry=entry,
                entity_id=entity,
                start=start,
                end=end,
                ingested_at=fetched_at,
            )
        else:
            payload = self.client.get_json(route.path, params)
            assert route.field is not None
            raw = parse_imbalance_rows(
                payload,
                entry=entry,
                field=route.field,
                entity_id=entity,
                ingested_at=fetched_at,
            )
        if not raw:
            return normalize_frame(pl.DataFrame(schema=SERIES_SCHEMA))
        frame = normalize_frame(pl.DataFrame(raw, schema=SERIES_SCHEMA))
        return frame.filter(
            (pl.col("ts_start_utc") >= start.astimezone(UTC))
            & (pl.col("ts_start_utc") < end.astimezone(UTC))
        )

    def snapshot(self, key: str) -> pl.DataFrame:
        raise SourceError("eSett has no overwritten forecast series")

    def licence(self) -> LicenceInfo:
        return ESETT_LICENCE

