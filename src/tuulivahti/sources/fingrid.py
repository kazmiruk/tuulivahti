"""Fingrid Open Data: HTTP client and source plugin.

Purpose: collect Fingrid datasets (wind production and forecasts, imbalance and balancing market
data, consumption) into canonical frames, respecting the published limits (one request every 2 s,
10 000 per 24 h per key) and recording forecasts together with the time they were available.
Inputs: `FINGRID_API_KEY`, the catalogue (dataset IDs, resolution, issue rules) and a
`RateLimiter`. Endpoint (V1): `GET /api/datasets/{id}/data?startTime&endTime&format=json&pageSize
&page`, key in the `x-api-key` header, rows `datasetId, startTime, endTime, value`, newest first,
only page 1 reports `lastPage`.
Outputs: `FingridClient.dataset_rows` (all pages) and `FingridPlugin.fetch/snapshot/licence`
returning canonical frames. Resolution is taken from each row's own interval, so a series that
switches from hourly to 15 minutes is stored as delivered. Overwritten forecasts (`snapshot: true`)
are available only through `snapshot()`: their history is not trusted (V2).
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 2),
docs/sources.md (Fingrid) and design.md (D4, D5).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import polars as pl

from tuulivahti.data.asof import apply_issue_rule
from tuulivahti.data.catalog import Catalog, CatalogEntry
from tuulivahti.data.schema import SERIES_SCHEMA, normalize_frame
from tuulivahti.secrets import mask
from tuulivahti.sources.base import (
    AuthenticationError,
    LicenceInfo,
    SnapshotOnly,
    SourceError,
    SourceUnavailable,
)
from tuulivahti.sources.ratelimit import RateLimiter

log = logging.getLogger("tuulivahti.fingrid")

API_BASE = "https://data.fingrid.fi/api"
MAX_PAGE_SIZE = 20_000  # larger values return HTTP 422 (V1)
MIN_INTERVAL_S = 2.0  # published: one request every two seconds
DAILY_LIMIT = 10_000  # published: requests per 24 hours
MAX_ATTEMPTS = 5
BACKOFF_S = 2.0
RETRY_AFTER_CAP_S = 60.0


def fingrid_limiter(state_dir: Path, **overrides: Any) -> RateLimiter:
    """The limiter every Fingrid caller on this machine shares (state under `state_dir`)."""
    options: dict[str, Any] = {
        "min_interval_s": MIN_INTERVAL_S,
        "daily_limit": DAILY_LIMIT,
        "stop_fraction": 0.95,
    }
    options.update(overrides)
    return RateLimiter(Path(state_dir) / "fingrid_ratelimit.json", **options)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class FingridClient:
    """Thin client: rate limiting, retries with exponential backoff, pagination."""

    def __init__(
        self,
        api_key: str,
        limiter: RateLimiter,
        *,
        http: httpx.Client | None = None,
        base_url: str = API_BASE,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = MAX_ATTEMPTS,
        backoff_s: float = BACKOFF_S,
        page_size: int = MAX_PAGE_SIZE,
    ) -> None:
        if not api_key.strip():
            raise AuthenticationError("FINGRID_API_KEY is empty: set it in .env (see .env.example)")
        if not 0 < page_size <= MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be 1..{MAX_PAGE_SIZE}")
        self._api_key = api_key.strip()
        self.limiter = limiter
        self._http = http or httpx.Client(timeout=60)
        self._base_url = base_url.rstrip("/")
        self._sleep = sleep
        self.max_attempts = max_attempts
        self.backoff_s = backoff_s
        self.page_size = page_size

    # ------------------------------------------------------------------ HTTP

    def _get(self, path: str, params: Mapping[str, Any]) -> httpx.Response:
        headers = {"x-api-key": self._api_key, "Accept": "application/json"}
        delay = self.backoff_s
        for attempt in range(1, self.max_attempts + 1):
            self.limiter.acquire()  # raises BudgetExhausted when the daily budget is spent
            log.info(
                "request GET %s page=%s attempt=%d x-api-key=%s",
                path,
                params.get("page"),
                attempt,
                mask(self._api_key),
            )
            try:
                response = self._http.get(
                    self._base_url + path, params=dict(params), headers=headers
                )
            except httpx.TransportError as exc:
                reason = f"network error ({type(exc).__name__})"
                retry_after = None
            else:
                status = response.status_code
                if status == 200:
                    return response
                if status in (401, 403):
                    raise AuthenticationError(f"Fingrid rejected the API key (HTTP {status})")
                if status != 429 and status < 500:
                    raise SourceError(f"Fingrid {path}: HTTP {status}: {response.text[:200]}")
                reason = f"HTTP {status}"
                retry_after = response.headers.get("Retry-After")
            if attempt == self.max_attempts:
                raise SourceUnavailable(f"Fingrid {path}: {reason} after {attempt} attempts")
            wait = delay
            if retry_after and retry_after.isdigit():
                wait = min(float(retry_after), RETRY_AFTER_CAP_S)
            log.warning("retry %s in %.0f s (%s, attempt %d)", path, wait, reason, attempt)
            self._sleep(wait)
            delay *= 2
        raise AssertionError("unreachable")  # pragma: no cover

    def dataset_rows(self, dataset_id: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """All rows of a dataset between `start` and `end`, following pagination."""
        for name, value in (("start", start), ("end", end)):
            if value.tzinfo is None:
                raise ValueError(f"{name} must be timezone-aware")
        path = f"/datasets/{dataset_id}/data"
        params: dict[str, Any] = {
            "startTime": _iso(start),
            "endTime": _iso(end),
            "format": "json",
            "pageSize": self.page_size,
            "page": 1,
        }
        first = self._get(path, params).json()
        rows: list[dict[str, Any]] = list(first.get("data", []))
        pagination = first.get("pagination", {})
        last_page = int(pagination.get("lastPage") or 1)
        for page in range(2, last_page + 1):
            params["page"] = page
            rows.extend(self._get(path, params).json().get("data", []))
        total = pagination.get("total")
        if total is not None and int(total) != len(rows):
            log.warning("dataset %s: expected %s rows, received %d", dataset_id, total, len(rows))
        return rows

    @classmethod
    def from_env(cls, env: Mapping[str, str], state_dir: Path, **kwargs: Any) -> FingridClient:
        return cls(env.get("FINGRID_API_KEY", ""), fingrid_limiter(state_dir), **kwargs)


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def rows_to_frame(
    entry: CatalogEntry, rows: list[dict[str, Any]], *, ingested_at: datetime
) -> pl.DataFrame:
    """Convert Fingrid rows to a canonical frame (without issue times)."""
    starts = [_parse_time(r["startTime"]) for r in rows]
    ends = [_parse_time(r["endTime"]) for r in rows]
    n = len(rows)
    columns = {
        "key": [entry.key] * n,
        "entity_id": [entry.entity_id] * n,
        "ts_start_utc": starts,
        "ts_end_utc": ends,
        "value": [None if r.get("value") is None else float(r["value"]) for r in rows],
        "unit": [entry.unit] * n,
        "resolution_s": [int((e - s).total_seconds()) for s, e in zip(starts, ends, strict=True)],
        "issued_at_utc": [None] * n,
        "source": ["fingrid"] * n,
        "source_id": [entry.source_id] * n,
        "quality_flag": [None] * n,
        "ingested_at_utc": [ingested_at] * n,
    }
    return normalize_frame(pl.DataFrame(columns, schema=SERIES_SCHEMA))


def chunk_windows(
    entry: CatalogEntry, start: datetime, end: datetime, *, max_rows: int = MAX_PAGE_SIZE
) -> Iterator[tuple[datetime, datetime]]:
    """Split `[start, end)` into whole-day windows of at most about `max_rows` rows each.

    Used by backfills so that one chunk is about one request and progress can be checkpointed.
    """
    days = max(1, (max_rows * entry.resolution_s) // 86_400)
    step = timedelta(days=days)
    cursor = start
    while cursor < end:
        upper = min(cursor + step, end)
        yield cursor, upper
        cursor = upper


class FingridPlugin:
    """Source plugin for Fingrid Open Data."""

    name = "fingrid"

    def __init__(
        self,
        catalog: Catalog,
        client: FingridClient,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.catalog = catalog
        self.client = client
        self._clock = clock

    def _entry(self, key: str) -> CatalogEntry:
        entry = self.catalog.get(key)
        if entry.source != self.name:
            raise SourceError(f"series {key!r} belongs to source {entry.source!r}, not fingrid")
        return entry

    def fetch(self, key: str, start: datetime, end: datetime) -> pl.DataFrame:
        """Rows with `start <= ts_start_utc < end`; not allowed for overwritten forecasts."""
        entry = self._entry(key)
        if entry.snapshot:
            raise SnapshotOnly(
                f"{key} is an overwritten forecast: use snapshot(); its history is not as-of safe"
            )
        fetched_at = self._clock()
        rows = self.client.dataset_rows(entry.source_id, start, end)
        frame = rows_to_frame(entry, rows, ingested_at=fetched_at)
        frame = frame.filter(
            (pl.col("ts_start_utc") >= start.astimezone(UTC))
            & (pl.col("ts_start_utc") < end.astimezone(UTC))
        )
        return apply_issue_rule(frame, entry, fetched_at=fetched_at)

    def snapshot(self, key: str) -> pl.DataFrame:
        """The current forecast horizon, stamped with the time it was received."""
        entry = self._entry(key)
        if not entry.snapshot or entry.snapshot_horizon_s is None:
            raise SourceError(f"{key} is not a snapshot series")
        now = self._clock()
        step = entry.resolution_s
        epoch = int(now.timestamp())
        window_start = datetime.fromtimestamp(epoch - epoch % step, UTC)
        window_end = window_start + timedelta(seconds=entry.snapshot_horizon_s)
        rows = self.client.dataset_rows(entry.source_id, window_start, window_end)
        fetched_at = self._clock()  # the forecast is known to us from the end of the download
        frame = rows_to_frame(entry, rows, ingested_at=fetched_at)
        frame = frame.filter(pl.col("ts_start_utc") < window_end)
        return apply_issue_rule(frame, entry, fetched_at=fetched_at)

    def licence(self) -> LicenceInfo:
        return LicenceInfo(
            source="fingrid",
            licence="Creative Commons Attribution 4.0 (CC BY 4.0)",
            url="https://creativecommons.org/licenses/by/4.0/",
            attribution=(
                "Contains data from Fingrid Open Data (https://data.fingrid.fi), CC BY 4.0."
            ),
            notes="API limits: 10 000 requests per 24 h and one per 2 s per key.",
        )
