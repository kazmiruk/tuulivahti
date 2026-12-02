"""Contract every data source implements, plus the errors plugins raise.

Purpose: storage, quality, settlement and benchmark code work with any source because all of them
return the same canonical frames. A plugin exposes `fetch(key, start, end)` for observations and
once-published forecasts, `snapshot(key)` for forecasts that the source overwrites, and
`licence()` for attribution.
Inputs: series keys from the catalogue and aware UTC datetimes.
Outputs: polars frames in the canonical schema (see `tuulivahti.data.schema`), with
`issued_at_utc` already set according to the catalogue's `issue_rule`.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 2) and
docs/architecture.md (Source plugins).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

import polars as pl


class SourceError(RuntimeError):
    """A source request failed in a way retrying will not fix (bad request, bad response)."""


class SourceUnavailable(SourceError):
    """All retry attempts failed (HTTP 429/5xx or network errors); other keys may continue."""


class AuthenticationError(SourceError):
    """The source rejected the credentials (HTTP 401/403) or none are configured."""


class BudgetExhausted(SourceError):
    """The persisted request budget of the last 24 hours is used up; resume later."""


class SnapshotOnly(SourceError):
    """The key is an overwritten forecast: only `snapshot()` is valid, history is not trusted."""


@dataclass(frozen=True)
class LicenceInfo:
    """Terms under which a source's data may be used, for `ATTRIBUTION.md`."""

    source: str
    licence: str
    url: str
    attribution: str
    notes: str = ""


@runtime_checkable
class SourcePlugin(Protocol):
    name: str

    def fetch(self, key: str, start: datetime, end: datetime) -> pl.DataFrame:
        """Rows of `key` with `start <= ts_start_utc < end`, as delivered (native resolution)."""
        ...

    def snapshot(self, key: str) -> pl.DataFrame:
        """The full current forecast horizon of an overwritten forecast, issued now."""
        ...

    def licence(self) -> LicenceInfo: ...
