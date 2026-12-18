"""FMI Open Data WFS: station weather, soundings, MEPS snapshots (M1).

Purpose: ingest observations and optional MEPS surface snapshots via plain WFS HTTP (no GPL
``fmiopendata``). ``issued_at_utc`` for observations equals the measurement time.
Inputs: ``config/fmi.yaml``, shared rate limiter under ``data/state/``.
Outputs: canonical store rows; MEPS GRIB cached under ``cache/fmi_meps/``.
Reference: openspec/changes/m1-weather-and-fleet/explainer.md; docs/sources.md (FMI).
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

import httpx
import polars as pl

from tuulivahti.config import EcmwfPoint, FmiConfig, FmiStation
from tuulivahti.data.asof import apply_issue_rule
from tuulivahti.data.catalog import Catalog, CatalogEntry
from tuulivahti.data.schema import SERIES_SCHEMA, normalize_frame
from tuulivahti.sources.base import LicenceInfo, SourceError, SourceUnavailable
from tuulivahti.sources.ratelimit import RateLimiter

log = logging.getLogger("tuulivahti.fmi")

WFS = "https://opendata.fmi.fi/wfs"
OBS_QUERY = "fmi::observations::weather::timevaluepair"
SOUNDING_QUERY = "fmi::observations::weather::sounding::multipointcoverage"
MEPS_QUERY = "fmi::forecast::harmonie::surface::grid"
MIN_INTERVAL_S = 0.5
DAILY_LIMIT = 50_000

PARAM_MAP: dict[str, str] = {
    "ws_10min": "ws_10min",
    "wd_10min": "wd_10min",
    "wg_10min": "wg_10min",
    "t2m": "t2m",
    "WSP_PT1S_AVG": "wsp_sounding",
    "WDP_PT1S_AVG": "wdp_sounding",
    "TAP_PT1S_AVG": "tap_sounding",
}


def fmi_limiter(state_dir: Path) -> RateLimiter:
    return RateLimiter(
        Path(state_dir) / "fmi_ratelimit.json",
        min_interval_s=MIN_INTERVAL_S,
        daily_limit=DAILY_LIMIT,
        stop_fraction=0.95,
    )


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def _wfs_exception(xml: str) -> str | None:
    match = re.search(r"<(?:ows:)?ExceptionText>([^<]+)</(?:ows:)?ExceptionText>", xml)
    return match.group(1) if match else None


def parse_weather_timevaluepair(
    xml: str,
    *,
    allowed_fmisids: set[int],
    ingested_at: datetime,
) -> list[dict[str, object]]:
    """Parse station time series members; skip NaN values."""
    if (exc := _wfs_exception(xml)) is not None:
        raise SourceError(f"FMI WFS: {exc}")
    root = ET.fromstring(xml)
    rows: list[dict[str, object]] = []
    for member in root.findall(".//{*}member"):
        obs = member.find(".//{*}PointTimeSeriesObservation")
        if obs is None:
            continue
        prop = obs.find(".//{*}observedProperty")
        href = prop.get("{http://www.w3.org/1999/xlink}href", "") if prop is not None else ""
        param_match = re.search(r"param=([^&]+)", href)
        if not param_match:
            continue
        param = param_match.group(1)
        fmisid: int | None = None
        for id_el in obs.findall(".//{*}identifier"):
            if (
                id_el.get("codeSpace") == "http://xml.fmi.fi/namespace/stationcode/fmisid"
                and id_el.text
            ):
                text = id_el.text.strip()
                if text.isdigit():
                    fmisid = int(text)
                break
        if fmisid is None:
            continue
        if fmisid not in allowed_fmisids:
            continue
        for point in obs.findall(".//{*}MeasurementTVP"):
            t_el, v_el = point.find("{*}time"), point.find("{*}value")
            if t_el is None or v_el is None or t_el.text is None or v_el.text is None:
                continue
            raw = v_el.text.strip()
            if raw.lower() in ("nan", "na", ""):
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            if math.isnan(value):
                continue
            ts = parse_iso(t_el.text.strip())
            rows.append(
                {
                    "fmisid": fmisid,
                    "param": param,
                    "ts": ts,
                    "value": value,
                    "ingested_at": ingested_at,
                }
            )
    return rows


def _rows_to_frame(
    raw: Iterable[dict[str, object]],
    entry: CatalogEntry,
    station_by_fmisid: Mapping[int, FmiStation],
    spacing_s: int,
) -> pl.DataFrame:
    records: list[dict[str, object]] = []
    for row in raw:
        if row["param"] != entry.source_id:
            continue
        station = station_by_fmisid.get(int(row["fmisid"]))  # type: ignore[arg-type]
        if station is None:
            continue
        ts = row["ts"]
        assert isinstance(ts, datetime)
        entity = str(row.get("entity_id") or station.id)
        records.append(
            {
                "key": entry.key,
                "entity_id": entity,
                "ts_start_utc": ts,
                "ts_end_utc": ts + timedelta(seconds=spacing_s),
                "value": float(row["value"]),  # type: ignore[arg-type]
                "unit": entry.unit,
                "resolution_s": spacing_s,
                "issued_at_utc": ts,
                "source": "fmi",
                "source_id": entry.source_id,
                "quality_flag": None,
                "ingested_at_utc": row["ingested_at"],
            }
        )
    if not records:
        return normalize_frame(pl.DataFrame(schema=SERIES_SCHEMA))
    return normalize_frame(pl.DataFrame(records, schema=SERIES_SCHEMA))


class FmiClient:
    def __init__(
        self,
        limiter: RateLimiter,
        *,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.limiter = limiter
        self._http = http or httpx.Client(timeout=120)
        self._sleep = sleep

    def get_feature(self, stored_query_id: str, **params: str) -> str:
        query = {
            "service": "WFS",
            "version": "2.0.0",
            "request": "getFeature",
            "storedquery_id": stored_query_id,
            **params,
        }
        delay = 2.0
        for attempt in range(1, 6):
            self.limiter.acquire()
            try:
                response = self._http.get(WFS, params=query)
            except httpx.TransportError as exc:
                reason = str(exc)
            else:
                if response.status_code == 200:
                    return response.text
                if (
                    response.status_code == 400
                    and (exc := _wfs_exception(response.text))
                    and "fmisid" in exc.lower()
                ):
                    raise SourceError(f"FMI WFS: {exc}")
                reason = f"HTTP {response.status_code}"
            if attempt == 5:
                raise SourceUnavailable(f"FMI WFS: {reason}")
            log.warning("FMI retry in %.0f s (%s)", delay, reason)
            self._sleep(delay)
            delay = min(delay * 2, 30.0)
        raise AssertionError("unreachable")  # pragma: no cover


FMI_LICENCE = LicenceInfo(
    source="fmi",
    licence="Creative Commons Attribution 4.0 (CC BY 4.0)",
    url="https://creativecommons.org/licenses/by/4.0/",
    attribution="Finnish Meteorological Institute open data, CC BY 4.0.",
    notes="Fetched from WFS without the GPL fmiopendata client.",
)


class FmiPlugin:
    name = "fmi"

    def __init__(
        self,
        catalog: Catalog,
        client: FmiClient,
        cfg: FmiConfig,
        *,
        points: list[EcmwfPoint] | None = None,
        meps_cache: Path | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.catalog = catalog
        self.client = client
        self.cfg = cfg
        self.points = points or []
        self.meps_cache = Path(meps_cache or Path("cache") / "fmi_meps")
        self._clock = clock
        self._stations = {s.fmisid: s for s in cfg.stations}
        self._allowed = set(self._stations)

    def _iso(self, moment: datetime) -> str:
        return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def fetch_observations(
        self, start: datetime, end: datetime, ingested_at: datetime
    ) -> list[dict]:
        rows: list[dict[str, object]] = []
        for station in self.cfg.stations:
            try:
                xml = self.client.get_feature(
                    OBS_QUERY,
                    fmisid=str(station.fmisid),
                    starttime=self._iso(start),
                    endtime=self._iso(end),
                    parameters=self.cfg.observation_parameters,
                    timestep="10",
                )
            except SourceError as exc:
                if "fmisid" in str(exc).lower():
                    log.warning(
                        "FMI skip station %s (fmisid=%d): %s",
                        station.id,
                        station.fmisid,
                        exc,
                    )
                    continue
                raise
            rows.extend(
                parse_weather_timevaluepair(
                    xml, allowed_fmisids=self._allowed, ingested_at=ingested_at
                )
            )
        return rows  # type: ignore[return-value]

    def fetch(self, key: str, start: datetime, end: datetime) -> pl.DataFrame:
        entry = self.catalog.get(key)
        if entry.source != self.name:
            raise SourceError(f"series {key!r} is not from FMI")
        if entry.snapshot:
            raise SourceError(f"{key} is a snapshot series; use snapshot()")
        ingested_at = self._clock()
        if entry.source_id in ("wsp_sounding", "wdp_sounding", "tap_sounding"):
            return self._fetch_soundings(entry, start, end, ingested_at)
        if entry.source_id not in PARAM_MAP:
            raise SourceError(f"unsupported FMI source_id {entry.source_id!r}")
        raw = self.fetch_observations(start, end, ingested_at)
        spacing = entry.resolution_s or 600
        return apply_issue_rule(
            _rows_to_frame(raw, entry, self._stations, spacing),
            entry,
            fetched_at=ingested_at,
        )

    def _fetch_soundings(
        self, entry: CatalogEntry, start: datetime, end: datetime, ingested_at: datetime
    ) -> pl.DataFrame:
        chunk = timedelta(hours=self.cfg.sounding_max_hours)
        raw: list[dict[str, object]] = []
        window = start
        while window < end:
            chunk_end = min(end, window + chunk)
            xml = self.client.get_feature(
                SOUNDING_QUERY,
                starttime=self._iso(window),
                endtime=self._iso(chunk_end),
            )
            raw.extend(self._parse_soundings_hub(xml, ingested_at))
            window = chunk_end
        spacing = entry.resolution_s or 1
        return apply_issue_rule(
            _rows_to_frame(raw, entry, self._stations, spacing),
            entry,
            fetched_at=ingested_at,
        )

    def _parse_soundings_hub(self, xml: str, ingested_at: datetime) -> list[dict[str, object]]:
        if (exc := _wfs_exception(xml)) is not None:
            raise SourceError(f"FMI soundings: {exc}")
        rows: list[dict[str, object]] = []
        for block in re.split(r"<wfs:member>", xml)[1:]:
            fmisid_m = re.search(
                r'codeSpace="http://xml.fmi.fi/namespace/stationcode/fmisid">(\d+)', block
            )
            if not fmisid_m:
                continue
            fmisid = int(fmisid_m.group(1))
            if fmisid not in self._allowed:
                continue
            launch_m = re.search(r"<gml:beginPosition>([^<]+)</gml:beginPosition>", block)
            if not launch_m:
                continue
            launch = parse_iso(launch_m.group(1))
            param_m = re.search(r"param=([^&]+)", block)
            fmi_param = param_m.group(1) if param_m else ""
            if fmi_param not in PARAM_MAP:
                continue
            param_key = PARAM_MAP[fmi_param]
            pos_m = re.search(r"<gmlcov:positions>\s*([\s\S]*?)\s*</gmlcov:positions>", block)
            val_m = re.search(
                r"<gml:doubleOrNilReasonTupleList>\s*([\s\S]*?)\s*</gml:doubleOrNilReasonTupleList>",
                block,
            )
            if not pos_m or not val_m:
                continue
            pos = [float(x) for x in pos_m.group(1).split()]
            if len(pos) % 4 != 0:
                continue
            vals = [float(x) for x in val_m.group(1).split()]
            n = min(len(pos) // 4, len(vals))
            station = self._stations[fmisid]
            for i in range(n):
                height = pos[i * 4 + 2]
                if height < 100.0 or height > 200.0:
                    continue
                value = vals[i]
                if math.isnan(value):
                    continue
                entity = f"{station.id}_{int(round(height))}m"
                rows.append(
                    {
                        "fmisid": fmisid,
                        "param": param_key,
                        "ts": launch,
                        "value": value,
                        "ingested_at": ingested_at,
                        "entity_id": entity,
                    }
                )
        return rows

    def snapshot(self, key: str) -> pl.DataFrame:
        entry = self.catalog.get(key)
        if not entry.snapshot:
            raise SourceError(f"{key} is not a snapshot key")
        if entry.source_id != "meps_ws_10m":
            raise SourceError(f"snapshot not implemented for {entry.source_id}")
        return self._meps_snapshot(entry)

    def _meps_snapshot(self, entry: CatalogEntry) -> pl.DataFrame:
        ingested_at = self._clock()
        end = ingested_at
        start = end - timedelta(hours=24)
        xml = self.client.get_feature(
            MEPS_QUERY,
            starttime=self._iso(start),
            endtime=self._iso(end),
        )
        urls = re.findall(r"https://opendata\.fmi\.fi/download[^<]+format=grib2[^<]*", xml)
        if not urls:
            raise SourceUnavailable("FMI MEPS: no GRIB download URL in WFS response")
        url = urls[-1].replace("&amp;", "&")
        origin_m = re.search(r"origintime=([^&]+)", url)
        init = parse_iso(origin_m.group(1)) if origin_m else ingested_at
        self.limiter.acquire()
        response = self.client._http.get(url)
        if response.status_code != 200:
            raise SourceUnavailable(f"FMI MEPS GRIB: HTTP {response.status_code}")
        self.meps_cache.mkdir(parents=True, exist_ok=True)
        path = self.meps_cache / f"meps_{init:%Y%m%d%H}.grib2"
        path.write_bytes(response.content)
        if not self.points:
            raise SourceError("MEPS snapshot needs sampling points from config/ecmwf.yaml")
        rows = _meps_sample_points(path, self.points, entry, init, ingested_at)
        return apply_issue_rule(rows, entry, fetched_at=ingested_at)

    def licence(self) -> LicenceInfo:
        return FMI_LICENCE


def _meps_sample_points(
    grib_path: Path,
    points: list[EcmwfPoint],
    entry: CatalogEntry,
    init: datetime,
    ingested_at: datetime,
) -> pl.DataFrame:
    import eccodes

    from tuulivahti.sources.ecmwf import decode_message

    msg: bytes | None = None
    step_h = 0
    with grib_path.open("rb") as handle:
        while True:
            gid = eccodes.codes_grib_new_from_file(handle)
            if gid is None:
                break
            try:
                name = eccodes.codes_get(gid, "shortName", ktype=str, default="")
                long_name = str(eccodes.codes_get(gid, "name", ktype=str, default=""))
                if name not in ("10si", "si10", "ws") and "Wind speed" not in long_name:
                    continue
                step_h = int(eccodes.codes_get(gid, "step"))
                msg = eccodes.codes_get_message(gid)
            finally:
                eccodes.codes_release(gid)
            if msg is not None:
                break
    if msg is None:
        raise SourceError(f"no 10 m wind in MEPS GRIB {grib_path}")
    grid = decode_message(msg)
    valid = init + timedelta(hours=step_h)

    records = []
    spacing = entry.resolution_s or 3600
    for point in points:
        records.append(
            {
                "key": entry.key,
                "entity_id": point.id,
                "ts_start_utc": valid,
                "ts_end_utc": valid + timedelta(seconds=spacing),
                "value": grid.sample(point.lat, point.lon),
                "unit": entry.unit,
                "resolution_s": spacing,
                "issued_at_utc": ingested_at,
                "source": "fmi",
                "source_id": entry.source_id,
                "quality_flag": None,
                "ingested_at_utc": ingested_at,
            }
        )
    return normalize_frame(pl.DataFrame(records, schema=SERIES_SCHEMA))
