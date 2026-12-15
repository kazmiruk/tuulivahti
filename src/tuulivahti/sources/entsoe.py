"""ENTSO-E Transparency Platform: HTTP client and source plugin (A44 prices, A69 wind).

Purpose: store the Finnish day-ahead price (bidding zone 10YFI-1--------U) at its native
resolution, with explicit gaps where the platform publishes no value for a position.
Inputs: `ENTSOE_TOKEN` (sent as the `securityToken` query parameter, never logged), the catalogue
(`source_id` = document type `A44`) and a `RateLimiter`.
Outputs: `EntsoeClient.day_ahead_xml` (raw response), `parse_day_ahead` (canonical frame and the
list of missing positions) and `EntsoePlugin.fetch/snapshot/licence`.
Facts used (V8, checked 2026-12-02, spikes/v8_entsoe_dayahead.py): the series is `PT60M` before
the day-ahead change of 1 October 2025 and `PT15M` after it; each `Point` carries a 1-based
`position`; the time of a position is `period start + (position - 1) * resolution`, in UTC, so
daylight-saving days need no special handling. The curve type is `A03` (variable sized block):
a position whose price equals the previous one is omitted, so an omitted position takes the
previous price (checked on 2025-10-03: the positions 6, 11, 12, 14-16 and 28 repeat their
predecessor). For a curve type without that convention an omitted position is a real gap: it is
reported and not filled. Errors arrive as an `Acknowledgement_MarketDocument` with a reason code.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 2) and
docs/sources.md (ENTSO-E Transparency Platform).
"""

from __future__ import annotations

import io
import logging
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import polars as pl

from tuulivahti.data.asof import apply_issue_rule
from tuulivahti.data.catalog import Catalog, CatalogEntry
from tuulivahti.data.events import EVENT_ROW_ID, EVENT_SCHEMA
from tuulivahti.data.schema import SERIES_SCHEMA, normalize_frame
from tuulivahti.sources.base import (
    AuthenticationError,
    LicenceInfo,
    SnapshotOnly,
    SourceError,
    SourceUnavailable,
)
from tuulivahti.sources.ratelimit import RateLimiter

log = logging.getLogger("tuulivahti.entsoe")
# httpx logs every request URL at INFO, and the URL carries the security token: keep it out of logs.
logging.getLogger("httpx").setLevel(logging.WARNING)

API_BASE = "https://web-api.tp.entsoe.eu/api"
FI_BIDDING_ZONE = "10YFI-1--------U"
DAY_AHEAD_PRICE = "A44"
WIND_FORECAST = "A69"
WIND_ONSHORE = "B19"
# Live A69 for psrType=B19 often tags the series A93 (wind), not B19; V14 2026-12-15.
WIND_PSR_ONSHORE_CODES = frozenset({WIND_ONSHORE, "A93"})
PROCESS_DAY_AHEAD = "A01"
PROCESS_INTRADAY = "A40"
WIND_KEYS: dict[str, tuple[str, bool]] = {
    "wind_fcst_entsoe_da": (PROCESS_DAY_AHEAD, False),
    "wind_fcst_entsoe_id": (PROCESS_INTRADAY, True),
}
UNAVAILABILITY_DOCS = frozenset({"A77", "A80"})
BIDDING_ZONE_PARAM = "biddingZone_Domain"
NS_URI = "urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3"
RESOLUTIONS_S = {"PT15M": 900, "PT30M": 1800, "PT60M": 3600}
WINDOW = timedelta(days=30)  # one request covers at most a month (keeps responses small)
# Assumptions, not published numbers in docs/sources.md: keep requests sparse and sequential.
MIN_INTERVAL_S = 2.0
DAILY_LIMIT = 5_000
STOP_FRACTION = 0.95
MAX_ATTEMPTS = 4
BACKOFF_S = 5.0
NO_DATA_CODE = "999"  # "No matching data found" acknowledgement
REPEAT_CURVE = "A03"  # variable sized block: a repeated price is omitted


def entsoe_limiter(state_dir: Path, **overrides: Any) -> RateLimiter:
    """The limiter every ENTSO-E call on this machine shares (state under `state_dir`)."""
    options: dict[str, Any] = {
        "min_interval_s": MIN_INTERVAL_S,
        "daily_limit": DAILY_LIMIT,
        "stop_fraction": STOP_FRACTION,
    }
    options.update(overrides)
    return RateLimiter(Path(state_dir) / "entsoe_ratelimit.json", **options)


def _period_starts(start: datetime, end: datetime) -> Iterator[tuple[datetime, datetime]]:
    current = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    stop = end.astimezone(UTC)
    while current < stop:
        upper = min(current + WINDOW, stop)
        yield current, upper
        current = upper


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y%m%d%H%M")


class EntsoeClient:
    """Thin client: rate limiting, retries on transient failures, one request per window."""

    def __init__(
        self,
        token: str,
        limiter: RateLimiter,
        *,
        http: httpx.Client | None = None,
        base_url: str = API_BASE,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = MAX_ATTEMPTS,
        backoff_s: float = BACKOFF_S,
    ) -> None:
        if not token.strip():
            raise AuthenticationError("ENTSOE_TOKEN is empty: set it in .env (see .env.example)")
        self._token = token.strip()
        self.limiter = limiter
        self._http = http or httpx.Client(timeout=90)
        self._base_url = base_url
        self._sleep = sleep
        self.max_attempts = max_attempts
        self.backoff_s = backoff_s

    def generation_forecast_xml(
        self, start: datetime, end: datetime, *, process_type: str, psr_type: str = WIND_ONSHORE
    ) -> str:
        """Raw XML of wind generation forecast A69 for `[start, end)` (UTC)."""
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start and end must be timezone-aware")
        params = {
            "securityToken": self._token,
            "documentType": WIND_FORECAST,
            "processType": process_type,
            "psrType": psr_type,
            "in_Domain": FI_BIDDING_ZONE,
            "periodStart": _stamp(start),
            "periodEnd": _stamp(end),
        }
        return self._get_xml(params, label=f"A69/{process_type}")

    def unavailability_payload(
        self,
        document_type: str,
        start: datetime,
        end: datetime,
        *,
        by_update_time: bool = False,
        offset: int = 0,
    ) -> bytes:
        """ZIP archive of ``Unavailability_MarketDocument`` XML files (15.1, V19)."""
        if document_type not in UNAVAILABILITY_DOCS:
            raise ValueError(f"unsupported unavailability document type {document_type!r}")
        params: dict[str, str | int] = {
            "securityToken": self._token,
            "documentType": document_type,
            BIDDING_ZONE_PARAM: FI_BIDDING_ZONE,
        }
        if by_update_time:
            params["periodStartUpdate"] = _stamp(start)
            params["periodEndUpdate"] = _stamp(end)
        else:
            params["periodStart"] = _stamp(start)
            params["periodEnd"] = _stamp(end)
        if offset:
            params["offset"] = offset
        return self._get_bytes(params, label=f"unavail/{document_type}")

    def unavailability_xmls(
        self,
        document_type: str,
        start: datetime,
        end: datetime,
        *,
        by_update_time: bool = False,
    ) -> list[bytes]:
        """All XML members for one query, following ``offset`` pagination (200-document cap)."""
        out: list[bytes] = []
        offset = 0
        while offset <= 4800:
            blob = self.unavailability_payload(
                document_type, start, end, by_update_time=by_update_time, offset=offset
            )
            names = _zip_xml_names(blob)
            if not names:
                break
            zf = zipfile.ZipFile(io.BytesIO(blob))
            out.extend(zf.read(name) for name in names)
            if len(names) < 200:
                break
            offset += 200
        return out

    def day_ahead_xml(self, start: datetime, end: datetime) -> str:
        """Raw XML of the day-ahead prices for `[start, end)` (UTC)."""
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start and end must be timezone-aware")
        params = {
            "securityToken": self._token,
            "documentType": DAY_AHEAD_PRICE,
            "in_Domain": FI_BIDDING_ZONE,
            "out_Domain": FI_BIDDING_ZONE,
            "periodStart": _stamp(start),
            "periodEnd": _stamp(end),
        }
        return self._get_xml(params, label="A44")

    def _get_bytes(self, params: dict[str, str | int], *, label: str) -> bytes:
        delay = self.backoff_s
        for attempt in range(1, self.max_attempts + 1):
            self.limiter.acquire()
            log.info("request %s attempt=%d", label, attempt)
            try:
                response = self._http.get(self._base_url, params=params)
            except httpx.TransportError as exc:
                reason = f"network error ({type(exc).__name__})"  # no URL: it holds the token
            else:
                if response.status_code == 200:
                    return response.content
                if response.status_code in (401, 403):
                    raise AuthenticationError(
                        f"ENTSO-E rejected the token (HTTP {response.status_code})"
                    )
                if response.status_code != 429 and response.status_code < 500:
                    raise SourceError(f"ENTSO-E {label}: HTTP {response.status_code}")
                reason = f"HTTP {response.status_code}"
            if attempt == self.max_attempts:
                raise SourceUnavailable(f"ENTSO-E {label}: {reason} after {attempt} attempts")
            log.warning("retry %s in %.0f s (%s, attempt %d)", label, delay, reason, attempt)
            self._sleep(delay)
            delay *= 2
        raise AssertionError("unreachable")  # pragma: no cover

    def _get_xml(self, params: dict[str, str], *, label: str) -> str:
        delay = self.backoff_s
        for attempt in range(1, self.max_attempts + 1):
            self.limiter.acquire()
            log.info("request %s attempt=%d", label, attempt)
            try:
                response = self._http.get(self._base_url, params=params)
            except httpx.TransportError as exc:
                reason = f"network error ({type(exc).__name__})"  # no URL: it holds the token
            else:
                if response.status_code == 200:
                    return response.text
                if response.status_code in (401, 403):
                    raise AuthenticationError(
                        f"ENTSO-E rejected the token (HTTP {response.status_code})"
                    )
                if response.status_code != 429 and response.status_code < 500:
                    raise SourceError(f"ENTSO-E {label}: HTTP {response.status_code}")
                reason = f"HTTP {response.status_code}"  # 599 is a gateway timeout, transient
            if attempt == self.max_attempts:
                raise SourceUnavailable(f"ENTSO-E {label}: {reason} after {attempt} attempts")
            log.warning("retry %s in %.0f s (%s, attempt %d)", label, delay, reason, attempt)
            self._sleep(delay)
            delay *= 2
        raise AssertionError("unreachable")  # pragma: no cover

    @classmethod
    def from_env(cls, env: Mapping[str, str], state_dir: Path, **kwargs: Any) -> EntsoeClient:
        return cls(env.get("ENTSOE_TOKEN", ""), entsoe_limiter(state_dir), **kwargs)


@dataclass
class ParsedPrices:
    frame: pl.DataFrame
    missing_positions: list[tuple[str, int]] = field(default_factory=list)  # (period start, pos)


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_day_ahead(xml_text: str, entry: CatalogEntry, *, ingested_at: datetime) -> ParsedPrices:
    """Convert an A44 response to canonical rows; report positions without a value.

    Raises `SourceError` for a response that is neither a price document nor "no data".
    """
    root = ET.fromstring(xml_text)
    if _localname(root.tag) == "Acknowledgement_MarketDocument":
        reason = next((el.text or "" for el in root.iter() if _localname(el.tag) == "code"), "")
        if reason == NO_DATA_CODE:
            return ParsedPrices(frame=normalize_frame(pl.DataFrame(schema=SERIES_SCHEMA)))
        text = next((el.text or "" for el in root.iter() if _localname(el.tag) == "text"), "")
        raise SourceError(f"ENTSO-E A44 acknowledgement {reason}: {text[:200]}")

    starts: list[datetime] = []
    ends: list[datetime] = []
    values: list[float] = []
    missing: list[tuple[str, int]] = []
    for series in root.iter():
        if _localname(series.tag) != "TimeSeries":
            continue
        currency = _child_text(series, "currency_Unit.name")
        unit = _child_text(series, "price_Measure_Unit.name")
        curve_type = _optional_text(series, "curveType")
        if currency != "EUR" or unit != "MWH":
            raise SourceError(f"ENTSO-E A44 unit {currency}/{unit} is not EUR/MWH")
        for period in (el for el in series if _localname(el.tag) == "Period"):
            res_text = _child_text(period, "resolution")
            if res_text not in RESOLUTIONS_S:
                raise SourceError(f"ENTSO-E A44 resolution {res_text!r} is not supported")
            step = timedelta(seconds=RESOLUTIONS_S[res_text])
            begin = _parse_utc(_child_text(period, "timeInterval", "start"))
            stop = _parse_utc(_child_text(period, "timeInterval", "end"))
            expected = int((stop - begin) / step)
            seen: dict[int, float] = {}
            for point in (el for el in period if _localname(el.tag) == "Point"):
                position = int(_child_text(point, "position"))
                seen[position] = float(_child_text(point, "price.amount"))
            previous: float | None = None
            for position in range(1, expected + 1):
                if position in seen:
                    previous = seen[position]
                elif curve_type == REPEAT_CURVE and previous is not None:
                    pass  # omitted because it equals the previous price
                else:
                    missing.append((begin.isoformat(), position))
                    continue
                s = begin + (position - 1) * step
                starts.append(s)
                ends.append(s + step)
                values.append(seen.get(position, previous))  # type: ignore[arg-type]
    n = len(starts)
    frame = pl.DataFrame(
        {
            "key": [entry.key] * n,
            "entity_id": [entry.entity_id] * n,
            "ts_start_utc": starts,
            "ts_end_utc": ends,
            "value": values,
            "unit": [entry.unit] * n,
            "resolution_s": [
                int((e - s).total_seconds()) for s, e in zip(starts, ends, strict=True)
            ],
            "issued_at_utc": [None] * n,
            "source": ["entsoe"] * n,
            "source_id": [entry.source_id] * n,
            "quality_flag": [None] * n,
            "ingested_at_utc": [ingested_at] * n,
        },
        schema={**SERIES_SCHEMA, "value": pl.Float64()},
    )
    return ParsedPrices(frame=normalize_frame(frame), missing_positions=missing)


@dataclass
class ParsedForecast:
    frame: pl.DataFrame
    missing_positions: list[tuple[str, int]] = field(default_factory=list)


def _series_psr_type(series: ET.Element) -> str | None:
    for name in ("psrType", "businessType"):
        found = _optional_text(series, name)
        if found:
            return found
    for el in series:
        if _localname(el.tag) == "MktPSRType":
            return _optional_text(el, "psrType")
    return None


def parse_wind_forecast(
    xml_text: str,
    entry: CatalogEntry,
    *,
    ingested_at: datetime,
    psr_type: str | None = WIND_ONSHORE,
) -> ParsedForecast:
    """Convert an A69 wind forecast document to canonical rows (MW, native resolution)."""
    root = ET.fromstring(xml_text)
    if _localname(root.tag) == "Acknowledgement_MarketDocument":
        reason = next((el.text or "" for el in root.iter() if _localname(el.tag) == "code"), "")
        if reason == NO_DATA_CODE:
            return ParsedForecast(frame=normalize_frame(pl.DataFrame(schema=SERIES_SCHEMA)))
        text = next((el.text or "" for el in root.iter() if _localname(el.tag) == "text"), "")
        raise SourceError(f"ENTSO-E A69 acknowledgement {reason}: {text[:200]}")

    starts: list[datetime] = []
    ends: list[datetime] = []
    values: list[float] = []
    missing: list[tuple[str, int]] = []
    for series in root.iter():
        if _localname(series.tag) != "TimeSeries":
            continue
        if psr_type is not None:
            found = _series_psr_type(series)
            if found is not None:
                if psr_type == WIND_ONSHORE and found not in WIND_PSR_ONSHORE_CODES:
                    continue
                if psr_type != WIND_ONSHORE and found != psr_type:
                    continue
        unit = _child_text(series, "quantity_Measure_Unit.name")
        if unit not in {"MAW", "MW"}:
            raise SourceError(f"ENTSO-E A69 unit {unit!r} is not MAW/MW")
        curve_type = _optional_text(series, "curveType")
        for period in (el for el in series if _localname(el.tag) == "Period"):
            res_text = _child_text(period, "resolution")
            if res_text not in RESOLUTIONS_S:
                raise SourceError(f"ENTSO-E A69 resolution {res_text!r} is not supported")
            step = timedelta(seconds=RESOLUTIONS_S[res_text])
            begin = _parse_utc(_child_text(period, "timeInterval", "start"))
            stop = _parse_utc(_child_text(period, "timeInterval", "end"))
            expected = int((stop - begin) / step)
            seen: dict[int, float] = {}
            for point in (el for el in period if _localname(el.tag) == "Point"):
                position = int(_child_text(point, "position"))
                seen[position] = float(_child_text(point, "quantity"))
            previous: float | None = None
            for position in range(1, expected + 1):
                if position in seen:
                    previous = seen[position]
                elif curve_type == REPEAT_CURVE and previous is not None:
                    pass
                else:
                    missing.append((begin.isoformat(), position))
                    continue
                s = begin + (position - 1) * step
                starts.append(s)
                ends.append(s + step)
                values.append(seen.get(position, previous))  # type: ignore[arg-type]
    n = len(starts)
    frame = pl.DataFrame(
        {
            "key": [entry.key] * n,
            "entity_id": [entry.entity_id] * n,
            "ts_start_utc": starts,
            "ts_end_utc": ends,
            "value": values,
            "unit": [entry.unit] * n,
            "resolution_s": [
                int((e - s).total_seconds()) for s, e in zip(starts, ends, strict=True)
            ],
            "issued_at_utc": [None] * n,
            "source": ["entsoe"] * n,
            "source_id": [entry.source_id] * n,
            "quality_flag": [None] * n,
            "ingested_at_utc": [ingested_at] * n,
        },
        schema={**SERIES_SCHEMA, "value": pl.Float64()},
    )
    return ParsedForecast(frame=normalize_frame(frame), missing_positions=missing)


def _child_text(element: ET.Element, *path: str) -> str:
    current: ET.Element | None = element
    for name in path:
        if current is None:
            break
        current = next((el for el in current if _localname(el.tag) == name), None)
    if current is None or current.text is None:
        raise SourceError(f"ENTSO-E response lacks {'/'.join(path)}")
    return current.text.strip()


def _optional_text(element: ET.Element, name: str) -> str | None:
    found = next((el for el in element if _localname(el.tag) == name), None)
    return found.text.strip() if found is not None and found.text else None


def _parse_utc(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)


def _parse_entsoe_instant(text: str) -> datetime:
    cleaned = text.strip().replace("Z", "+00:00")
    if len(cleaned) == 16 and cleaned[13] == ":":
        cleaned += ":00"
    return datetime.fromisoformat(cleaned).astimezone(UTC)


def _zip_xml_names(blob: bytes) -> list[str]:
    if not blob.startswith(b"PK"):
        return []
    return [n for n in zipfile.ZipFile(io.BytesIO(blob)).namelist() if n.endswith(".xml")]


def _series_resource(series: ET.Element) -> tuple[str | None, str | None, str | None]:
    mrid: str | None = None
    name: str | None = None
    psr: str | None = None
    for el in series.iter():
        tag = _localname(el.tag)
        if tag.endswith("RegisteredResource.mRID") and el.text:
            mrid = el.text.strip()
        elif tag.endswith("RegisteredResource.name") and el.text:
            name = el.text.strip()
        elif tag.endswith("psrType") and el.text:
            psr = el.text.strip()
    return mrid, name, psr


def _min_available_mw(series: ET.Element) -> float | None:
    quantities: list[float] = []
    for period in series.iter():
        if _localname(period.tag) not in ("Available_Period", "Period"):
            continue
        for point in period.iter():
            if _localname(point.tag) != "Point":
                continue
            q = _optional_text(point, "quantity")
            if q is not None:
                quantities.append(float(q))
    return min(quantities) if quantities else None


def _series_interval(series: ET.Element) -> tuple[datetime, datetime] | None:
    date = _optional_text(series, "start_DateAndOrTime.date")
    clock = _optional_text(series, "start_DateAndOrTime.time")
    end_date = _optional_text(series, "end_DateAndOrTime.date")
    end_clock = _optional_text(series, "end_DateAndOrTime.time")
    if date and clock and end_date and end_clock:
        start = _parse_entsoe_instant(f"{date}T{clock}")
        end = _parse_entsoe_instant(f"{end_date}T{end_clock}")
        return start, end
    for period in series.iter():
        if _localname(period.tag) not in ("Available_Period", "Period"):
            continue
        try:
            begin = _parse_entsoe_instant(_child_text(period, "timeInterval", "start"))
            stop = _parse_entsoe_instant(_child_text(period, "timeInterval", "end"))
            return begin, stop
        except SourceError:
            continue
    return None


def parse_unavailability_document(
    xml_bytes: bytes, entry: CatalogEntry, *, ingested_at: datetime
) -> pl.DataFrame:
    """One revision of an ENTSO-E unavailability document into event rows."""
    root = ET.fromstring(xml_bytes)
    if _localname(root.tag) != "Unavailability_MarketDocument":
        raise SourceError("ENTSO-E unavailability: not an Unavailability_MarketDocument")
    message_id = _child_text(root, "mRID")
    revision = int(_child_text(root, "revisionNumber"))
    published = _parse_entsoe_instant(_child_text(root, "createdDateTime"))
    records: list[dict[str, object]] = []
    for series in root.iter():
        if _localname(series.tag) != "TimeSeries":
            continue
        resource, resource_name, psr_type = _series_resource(series)
        if not resource:
            raise SourceError(f"ENTSO-E unavailability {message_id!r}: missing resource mRID")
        interval = _series_interval(series)
        if interval is None:
            continue
        start, end = interval
        value = _min_available_mw(series)
        if value is None:
            continue
        business = _optional_text(series, "businessType") or ""
        unit = _optional_text(series, "quantity_Measure_Unit.name") or entry.unit
        records.append(
            {
                "key": entry.key,
                "message_id": message_id,
                "document_version": revision,
                "published_at_utc": published,
                "entity_id": resource,
                "ts_start_utc": start,
                "ts_end_utc": end,
                "value": value,
                "unit": unit,
                "source": "entsoe",
                "source_id": entry.source_id,
                "business_type": business,
                "psr_type": psr_type or "",
                "resource_name": resource_name or "",
                "ingested_at_utc": ingested_at,
            }
        )
    if not records:
        return pl.DataFrame(schema=EVENT_SCHEMA)
    return pl.DataFrame(records, schema=EVENT_SCHEMA)


ENTSOE_LICENCE = LicenceInfo(
    source="entsoe",
    licence="ENTSO-E Transparency Platform terms of use",
    url="https://transparency.entsoe.eu/",
    attribution="Source: ENTSO-E Transparency Platform (transparency.entsoe.eu).",
    notes=(
        "Used for internal analysis only (V9, maintainer decision 2026-12-02): raw ENTSO-E "
        "series are not published or redistributed."
    ),
)


class EntsoePlugin:
    """Source plugin for ENTSO-E day-ahead prices (catalogue source `entsoe`)."""

    name = "entsoe"

    def __init__(
        self,
        catalog: Catalog,
        client: EntsoeClient,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.catalog = catalog
        self.client = client
        self._clock = clock

    def _entry(self, key: str) -> CatalogEntry:
        entry = self.catalog.get(key)
        if entry.source != self.name:
            raise SourceError(f"series {key!r} belongs to source {entry.source!r}, not entsoe")
        return entry

    def fetch(self, key: str, start: datetime, end: datetime) -> pl.DataFrame:
        """Rows with `start <= ts_start_utc < end`, at the native resolution of the response."""
        entry = self._entry(key)
        if entry.event:
            raise SourceError(f"{key} is stored as versioned events; use `fetch_events` via update")
        if entry.snapshot:
            raise SnapshotOnly(f"{key} is an overwritten forecast: use snapshot()")
        if key in WIND_KEYS:
            return self._fetch_wind(key, entry, start, end)
        fetched_at = self._clock()
        frames = []
        for window_start, window_end in _period_starts(start, end):
            xml_text = self.client.day_ahead_xml(window_start, window_end)
            parsed = parse_day_ahead(xml_text, entry, ingested_at=fetched_at)
            if parsed.missing_positions:
                log.warning(
                    "entsoe %s: %d position(s) without a value in %s",
                    key,
                    len(parsed.missing_positions),
                    window_start.date(),
                )
            frames.append(parsed.frame)
        frame = pl.concat(frames) if frames else normalize_frame(pl.DataFrame(schema=SERIES_SCHEMA))
        frame = frame.filter(
            (pl.col("ts_start_utc") >= start.astimezone(UTC))
            & (pl.col("ts_start_utc") < end.astimezone(UTC))
        )
        return apply_issue_rule(frame, entry, fetched_at=fetched_at)

    def _fetch_wind(
        self, key: str, entry: CatalogEntry, start: datetime, end: datetime
    ) -> pl.DataFrame:
        process_type, _ = WIND_KEYS[key]
        fetched_at = self._clock()
        frames: list[pl.DataFrame] = []
        for window_start, window_end in _period_starts(start, end):
            xml_text = self.client.generation_forecast_xml(
                window_start, window_end, process_type=process_type
            )
            parsed = parse_wind_forecast(xml_text, entry, ingested_at=fetched_at)
            if parsed.missing_positions:
                log.warning(
                    "entsoe %s: %d position(s) without a value in %s",
                    key,
                    len(parsed.missing_positions),
                    window_start.date(),
                )
            frames.append(parsed.frame)
        frame = pl.concat(frames) if frames else normalize_frame(pl.DataFrame(schema=SERIES_SCHEMA))
        frame = frame.filter(
            (pl.col("ts_start_utc") >= start.astimezone(UTC))
            & (pl.col("ts_start_utc") < end.astimezone(UTC))
        )
        return apply_issue_rule(frame, entry, fetched_at=fetched_at)

    def fetch_events(
        self,
        key: str,
        start: datetime,
        end: datetime,
        *,
        by_update_time: bool = False,
    ) -> pl.DataFrame:
        """ENTSO-E unavailability documents (catalogue ``event: true``, source_id A77 or A80)."""
        entry = self._entry(key)
        if not entry.event:
            raise SourceError(f"{key} is not an event catalogue entry")
        if entry.source_id not in UNAVAILABILITY_DOCS:
            raise SourceError(f"unsupported unavailability source_id {entry.source_id!r}")
        ingested_at = self._clock()
        parts: list[pl.DataFrame] = []
        for xml_bytes in self.client.unavailability_xmls(
            entry.source_id, start, end, by_update_time=by_update_time
        ):
            parts.append(parse_unavailability_document(xml_bytes, entry, ingested_at=ingested_at))
        if not parts:
            return pl.DataFrame(schema=EVENT_SCHEMA)
        return pl.concat(parts).unique(subset=EVENT_ROW_ID, keep="last")

    def snapshot(self, key: str) -> pl.DataFrame:
        entry = self._entry(key)
        if key not in WIND_KEYS or not entry.snapshot:
            raise SourceError(f"{key} is not a snapshot series")
        if entry.snapshot_horizon_s is None:
            raise SourceError(f"{key} has no snapshot_horizon_s")
        now = self._clock()
        step = entry.resolution_s
        epoch = int(now.timestamp())
        window_start = datetime.fromtimestamp(epoch - epoch % step, UTC)
        window_end = window_start + timedelta(seconds=entry.snapshot_horizon_s)
        # 14.1.D responses are day-blocked (V14); a short periodStart returns only the tail
        # of the current MTU window. Request from UTC midnight, then clip to the horizon.
        api_start = window_start.replace(hour=0, minute=0, second=0, microsecond=0)
        frame = self._fetch_wind(key, entry, api_start, window_end)
        return frame.filter(pl.col("ts_start_utc") >= window_start)

    def licence(self) -> LicenceInfo:
        return ENTSOE_LICENCE
