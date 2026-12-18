"""FMI WFS parsing tests (no live network)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from tuulivahti.sources.fmi import parse_weather_timevaluepair

ROOT = Path(__file__).resolve().parent
FIXTURE = ROOT / "fixtures" / "fmi_weather_kemi.xml"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def test_fmi__parse_weather_kemi_fixture() -> None:
    xml = FIXTURE.read_text(encoding="utf-8")
    rows = parse_weather_timevaluepair(xml, allowed_fmisids={101846}, ingested_at=NOW)
    assert rows
    params = {r["param"] for r in rows}
    assert "ws_10min" in params
    assert all(r["fmisid"] == 101846 for r in rows)
    assert all(isinstance(r["value"], float) for r in rows)
