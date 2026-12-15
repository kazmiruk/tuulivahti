"""Series catalogue: every series the system collects, loaded and validated from YAML.

Purpose: make "add a dataset" a configuration change. Each entry names the series (`key`), its
source and source ID, unit, expected resolution, backfill start and the flags `forecast`,
`snapshot` and `not_as_of`. Forecast entries also say how their `issued_at_utc` is determined
(`issue_rule`): `fetch_time` for snapshots of overwritten forecasts, or
`day_ahead_noon_helsinki` for forecasts published once at 12:00 Europe/Helsinki on D-1. Snapshot
entries also state how far ahead a snapshot reaches (`snapshot_horizon_s`).
Inputs: `config/catalog.yaml` (path argument).
Outputs: `Catalog` (immutable entries) or a `CatalogError` whose message names every faulty
entry and field, so a bad edit fails at startup instead of mid-run.
Explained in: openspec/changes/m0-markets-core/explainer.md ("How it works", step 1) and
docs/sources.md (dataset IDs).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
)

IssueRule = Literal["fetch_time", "day_ahead_noon_helsinki", "source_issue_time"]
_IDENT = r"^[a-z][a-z0-9_]*$"


class CatalogError(ValueError):
    """The catalogue file is unreadable or has invalid entries (message lists all problems)."""


def _as_text(value: Any) -> Any:
    """Dataset IDs are written as numbers in YAML (181) but handled as text (ENTSO-E codes)."""
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


class CatalogEntry(BaseModel):
    """One series in the catalogue."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str = Field(pattern=_IDENT, description="Unique series name used in the store")
    source: str = Field(pattern=_IDENT, description="Plugin name, e.g. fingrid or entsoe")
    source_id: Annotated[str, BeforeValidator(_as_text)] = Field(min_length=1)
    unit: str = Field(min_length=1)
    resolution_s: int = Field(gt=0, description="Expected native resolution in seconds")
    backfill_start: date
    entity_id: str = Field(default="FI", min_length=1)
    forecast: bool = False
    snapshot: bool = False
    not_as_of: bool = False
    issue_rule: IssueRule | None = Field(default=None, validate_default=True)
    snapshot_horizon_s: int | None = Field(
        default=None,
        gt=0,
        validate_default=True,
        description="Snapshot series: how far ahead one snapshot reaches (e.g. 259200 = 72 h)",
    )
    derived: bool = Field(
        default=False,
        description="Computed by this project from other series (no source to fetch from); "
        "update and backfill skip it",
    )
    event: bool = Field(
        default=False,
        description="Versioned outage or market message (events store, not time-series schema)",
    )
    backfill_chunk_days: int | None = Field(
        default=None,
        gt=0,
        description="Backfill window length in days when the default (about one page of rows) "
        "is not suitable, e.g. products that are large files",
    )
    description: str = ""

    @field_validator("snapshot")
    @classmethod
    def _snapshot_needs_forecast(cls, value: bool, info: ValidationInfo) -> bool:
        if value and not info.data.get("forecast"):
            raise ValueError("snapshot is only valid for forecast series (set forecast: true)")
        return value

    @field_validator("issue_rule")
    @classmethod
    def _issue_rule_matches_flags(cls, value: str | None, info: ValidationInfo) -> str | None:
        forecast, snapshot = info.data.get("forecast"), info.data.get("snapshot")
        if forecast and value is None:
            raise ValueError("forecast series must declare how issued_at_utc is determined")
        if snapshot and value != "fetch_time":
            raise ValueError("snapshot series must use issue_rule: fetch_time")
        if not forecast and value is not None:
            raise ValueError("only forecast series have an issue time; remove issue_rule")
        return value

    @field_validator("event")
    @classmethod
    def _event_not_forecast(cls, value: bool, info: ValidationInfo) -> bool:
        if value and (info.data.get("forecast") or info.data.get("snapshot")):
            raise ValueError("event keys cannot be forecast or snapshot series")
        return value

    @field_validator("snapshot_horizon_s")
    @classmethod
    def _horizon_matches_snapshot(cls, value: int | None, info: ValidationInfo) -> int | None:
        if info.data.get("snapshot") and value is None:
            raise ValueError("snapshot series must declare snapshot_horizon_s (seconds ahead)")
        if not info.data.get("snapshot") and value is not None:
            raise ValueError("only snapshot series have a horizon; remove snapshot_horizon_s")
        return value


class Catalog:
    """Validated, immutable collection of catalogue entries, addressable by key."""

    def __init__(self, entries: list[CatalogEntry]) -> None:
        self._entries = tuple(entries)
        self._by_key = {e.key: e for e in entries}

    def __iter__(self) -> Iterator[CatalogEntry]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, key: object) -> bool:
        return key in self._by_key

    def get(self, key: str) -> CatalogEntry:
        try:
            return self._by_key[key]
        except KeyError:
            raise KeyError(f"unknown series key {key!r}; known: {sorted(self._by_key)}") from None

    def by_source(self, source: str) -> list[CatalogEntry]:
        return [e for e in self._entries if e.source == source]

    @property
    def keys(self) -> list[str]:
        return [e.key for e in self._entries]


def _label(raw: Any, index: int) -> str:
    key = raw.get("key") if isinstance(raw, dict) else None
    return f"series '{key}' (entry #{index + 1})" if key else f"series entry #{index + 1}"


def _format_errors(error: ValidationError, label: str) -> list[str]:
    problems = []
    for item in error.errors():
        field = ".".join(str(part) for part in item["loc"]) or "(entry)"
        problems.append(f"{label}: field '{field}': {item['msg']}")
    return problems


def load_catalog(path: Path) -> Catalog:
    """Read and validate a catalogue file; raise `CatalogError` listing every problem."""
    try:
        document = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CatalogError(f"{path}: catalogue file not found (run `vahti init`)") from None
    except yaml.YAMLError as exc:
        raise CatalogError(f"{path}: not valid YAML: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("series"), list):
        raise CatalogError(f"{path}: expected a mapping with a 'series' list")

    entries: list[CatalogEntry] = []
    problems: list[str] = []
    seen: dict[str, int] = {}
    for index, raw in enumerate(document["series"]):
        label = _label(raw, index)
        if not isinstance(raw, dict):
            problems.append(f"{label}: must be a mapping of fields")
            continue
        try:
            entry = CatalogEntry.model_validate(raw)
        except ValidationError as exc:
            problems.extend(_format_errors(exc, label))
            continue
        if entry.key in seen:
            problems.append(f"{label}: field 'key': duplicate of entry #{seen[entry.key] + 1}")
            continue
        seen[entry.key] = index
        entries.append(entry)
    if problems:
        raise CatalogError(f"{path}: invalid catalogue\n  - " + "\n  - ".join(problems))
    return Catalog(entries)
