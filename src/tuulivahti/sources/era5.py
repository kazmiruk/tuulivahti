"""Copernicus ERA5 single levels at registry park locations (M1, not as-of).

Purpose: ingest 10 m and 100 m wind speed at each ``park_id`` for power-curve pretraining only.
Never used in cutoff-based tables (catalogue ``not_as_of: true``).
Inputs: ``CDSAPI_URL`` and ``CDSAPI_KEY``, ``config/era5.yaml``, latest ``wind_parks.parquet``.
Outputs: canonical observation rows; ``issued_at_utc`` is null.
Reference: openspec/changes/m1-weather-and-fleet/explainer.md; docs/sources.md (Copernicus ERA5).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from tuulivahti.config import Era5Config
from tuulivahti.data.catalog import Catalog, CatalogEntry
from tuulivahti.data.schema import SERIES_SCHEMA, empty_frame, normalize_frame
from tuulivahti.registry.parks import geocoded_parks
from tuulivahti.sources.base import AuthenticationError, LicenceInfo, SourceError
from tuulivahti.sources.ecmwf import Grid, decode_message

log = logging.getLogger("tuulivahti.era5")

DATASET = "reanalysis-era5-single-levels"

CDS_LICENCE = LicenceInfo(
    source="cds",
    licence="Copernicus Licence",
    url="https://cds.climate.copernicus.eu/",
    attribution="Contains modified Copernicus Climate Change Service information (ERA5).",
    notes="Reanalysis; flagged not_as_of in the catalogue.",
)

KEY_COMPONENTS: dict[str, tuple[str, str]] = {
    "era5_wind10": ("10u", "10v"),
    "era5_wind100": ("100u", "100v"),
}

CDS_VARIABLES: dict[str, str] = {
    "10u": "10m_u_component_of_wind",
    "10v": "10m_v_component_of_wind",
    "100u": "100m_u_component_of_wind",
    "100v": "100m_v_component_of_wind",
}


def wind_speed(u: float, v: float) -> float:
    return float(math.hypot(u, v))


def grib_valid_time(handle: object) -> datetime:
    import eccodes

    data_date = int(eccodes.codes_get(handle, "dataDate"))
    data_time = int(eccodes.codes_get(handle, "dataTime"))
    return datetime.strptime(f"{data_date}{data_time:04d}", "%Y%m%d%H%M").replace(tzinfo=UTC)


def iter_grib_messages(path: Path) -> Iterable[tuple[datetime, str, Grid]]:
    """Yield ``(valid_utc, short_name, grid)`` for each message in a GRIB file."""
    import eccodes

    with open(path, "rb") as handle_file:
        while True:
            handle = eccodes.codes_grib_new_from_file(handle_file)
            if handle is None:
                break
            try:
                short = str(eccodes.codes_get(handle, "shortName"))
                valid = grib_valid_time(handle)
                raw = eccodes.codes_get_message(handle)
            finally:
                eccodes.codes_release(handle)
            yield valid, short, decode_message(raw)


def fields_to_rows(
    parks: pl.DataFrame,
    fields: dict[tuple[datetime, str], Grid],
    *,
    entry: CatalogEntry,
    u_name: str,
    v_name: str,
    start: datetime,
    end: datetime,
    ingested_at: datetime,
) -> list[dict[str, object]]:
    """Sample u/v grids at park points and emit wind-speed rows in ``[start, end)``."""
    times = sorted({t for (t, _p) in fields})
    rows: list[dict[str, object]] = []
    for ts in times:
        if ts < start or ts >= end:
            continue
        u_grid = fields.get((ts, u_name))
        v_grid = fields.get((ts, v_name))
        if u_grid is None or v_grid is None:
            continue
        ts_end = ts + timedelta(seconds=entry.resolution_s)
        for park in parks.iter_rows(named=True):
            lat, lon = park["lat"], park["lon"]
            if lat is None or lon is None:
                continue
            try:
                speed = wind_speed(
                    u_grid.sample(float(lat), float(lon)),
                    v_grid.sample(float(lat), float(lon)),
                )
            except SourceError:
                continue
            rows.append(
                {
                    "key": entry.key,
                    "entity_id": str(park["park_id"]),
                    "ts_start_utc": ts,
                    "ts_end_utc": ts_end,
                    "value": speed,
                    "unit": entry.unit,
                    "resolution_s": entry.resolution_s,
                    "issued_at_utc": None,
                    "source": entry.source,
                    "source_id": entry.source_id,
                    "quality_flag": None,
                    "ingested_at_utc": ingested_at,
                }
            )
    return rows


def _months_in_window(start: datetime, end: datetime) -> list[tuple[str, str, list[str]]]:
    """Split ``[start, end)`` into CDS month requests: (year, month, days)."""
    groups: dict[tuple[str, str], set[int]] = {}
    cursor = start.astimezone(UTC)
    stop = end.astimezone(UTC)
    while cursor < stop:
        key = (f"{cursor.year:04d}", f"{cursor.month:02d}")
        groups.setdefault(key, set()).add(cursor.day)
        cursor += timedelta(days=1)
    out: list[tuple[str, str, list[str]]] = []
    for (year, month), day_set in sorted(groups.items()):
        days = [f"{d:02d}" for d in sorted(day_set)]
        out.append((year, month, days))
    return out


@dataclass
class CdsRetrieve:
    """Thin wrapper around ``cdsapi`` for tests."""

    url: str
    key: str
    cache_dir: Path
    retrieve_fn: Callable[..., object] | None = None

    def _client(self) -> object:
        import cdsapi

        return cdsapi.Client(url=self.url, key=self.key, quiet=True, verify=True)

    def download(
        self,
        *,
        year: str,
        month: str,
        days: list[str],
        variables: list[str],
        area: list[float],
        target: Path,
    ) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and target.stat().st_size > 0:
            log.info("era5 cache hit %s", target.name)
            return
        request = {
            "product_type": "reanalysis",
            "variable": variables,
            "year": year,
            "month": month,
            "day": days,
            "time": [f"{h:02d}:00" for h in range(24)],
            "area": area,
            "format": "grib",
        }
        log.info("era5 CDS retrieve %s-%s days=%d", year, month, len(days))
        if self.retrieve_fn is not None:
            self.retrieve_fn(DATASET, request, str(target))
            return
        client = self._client()
        client.retrieve(DATASET, request, str(target))


class Era5Plugin:
    name = "cds"

    def __init__(
        self,
        catalog: Catalog,
        client: CdsRetrieve,
        cfg: Era5Config,
        parks: pl.DataFrame,
    ) -> None:
        self.catalog = catalog
        self.client = client
        self.cfg = cfg
        self.parks = geocoded_parks(parks)
        if self.parks.is_empty():
            raise LookupError("registry snapshot has no geocoded parks")

    def _entry(self, key: str) -> CatalogEntry:
        try:
            return self.catalog.get(key)
        except KeyError as exc:
            raise SourceError(f"unknown catalogue key {key!r}") from exc

    def fetch(self, key: str, start: datetime, end: datetime) -> pl.DataFrame:
        if key not in KEY_COMPONENTS:
            raise SourceError(f"CDS plugin does not serve key {key!r}")
        if start >= end:
            return empty_frame()
        entry = self._entry(key)
        u_name, v_name = KEY_COMPONENTS[key]
        want = {u_name, v_name}
        variables = [CDS_VARIABLES[c] for c in (u_name, v_name)]
        ingested_at = datetime.now(UTC)
        start = start.astimezone(UTC)
        end = end.astimezone(UTC)
        raw_rows: list[dict[str, object]] = []
        chunk = timedelta(days=self.cfg.chunk_days)
        cursor = start
        while cursor < end:
            chunk_end = min(cursor + chunk, end)
            self._fetch_chunk(
                entry,
                cursor,
                chunk_end,
                variables,
                want,
                u_name,
                v_name,
                ingested_at,
                raw_rows,
            )
            cursor = chunk_end
        if not raw_rows:
            return empty_frame()
        return normalize_frame(pl.DataFrame(raw_rows, schema=SERIES_SCHEMA))

    def _fetch_chunk(
        self,
        entry: CatalogEntry,
        start: datetime,
        end: datetime,
        variables: list[str],
        want: set[str],
        u_name: str,
        v_name: str,
        ingested_at: datetime,
        raw_rows: list[dict[str, object]],
    ) -> None:
        for year, month, days in _months_in_window(start, end):
            tag = f"{entry.key}_{year}{month}_{'-'.join(days)}"
            target = self.client.cache_dir / f"{tag}.grib"
            try:
                self.client.download(
                    year=year,
                    month=month,
                    days=days,
                    variables=variables,
                    area=list(self.cfg.area),
                    target=target,
                )
            except Exception as exc:
                msg = str(exc).lower()
                if "invalid" in msg and "key" in msg:
                    raise AuthenticationError("CDS rejected the API key") from exc
                raise SourceError(f"CDS retrieve failed: {exc}") from exc
            fields: dict[tuple[datetime, str], Grid] = {}
            for valid, short, grid in iter_grib_messages(target):
                if short not in want:
                    continue
                fields[(valid, short)] = grid
            raw_rows.extend(
                fields_to_rows(
                    self.parks,
                    fields,
                    entry=entry,
                    u_name=u_name,
                    v_name=v_name,
                    start=start,
                    end=end,
                    ingested_at=ingested_at,
                )
            )

    def snapshot(self, key: str) -> pl.DataFrame:
        raise SourceError("ERA5 is reanalysis history only; use backfill")

    def licence(self) -> LicenceInfo:
        return CDS_LICENCE


def cds_client_from_env(
    env: Mapping[str, str],
    cache_dir: Path,
    *,
    retrieve_fn: Callable[..., object] | None = None,
) -> CdsRetrieve:
    url = (env.get("CDSAPI_URL") or "https://cds.climate.copernicus.eu/api").strip()
    key = (env.get("CDSAPI_KEY") or "").strip()
    if not key:
        raise LookupError("CDSAPI_KEY is not set (add it to .env)")
    return CdsRetrieve(url=url, key=key, cache_dir=cache_dir / "era5", retrieve_fn=retrieve_fn)
