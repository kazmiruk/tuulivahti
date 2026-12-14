"""Tests for the persistent rate limiter, checkpoints and secret masking (M0 task 3.1).

Spec: openspec/changes/m0-markets-core/specs/data-ingestion/spec.md ("Rate limits and
resilience", "Credentials").
"""

from __future__ import annotations

import logging

import pytest

from conftest import FakeClock, utc
from tuulivahti.secrets import MaskingFilter, mask, scrub
from tuulivahti.sources.base import BudgetExhausted
from tuulivahti.sources.checkpoint import Checkpoints
from tuulivahti.sources.ratelimit import RateLimiter


def limiter(tmp_path, clock, **kwargs):
    options = {"min_interval_s": 2.0, "daily_limit": 100, **kwargs}
    return RateLimiter(tmp_path / "state.json", clock=clock.time, sleep=clock.sleep, **options)


def test_rate_limits_and_resilience__requests_are_spaced_two_seconds_apart(tmp_path):
    clock = FakeClock()
    rl = limiter(tmp_path, clock)
    for _ in range(4):
        rl.acquire()
    assert clock.sleeps == [2.0, 2.0, 2.0]  # the first request needs no wait


def test_rate_limits_and_resilience__no_wait_when_enough_time_has_passed(tmp_path):
    clock = FakeClock()
    rl = limiter(tmp_path, clock)
    rl.acquire()
    clock.now += 10
    rl.acquire()
    assert clock.sleeps == []


def test_rate_limits_and_resilience__fingrid_daily_budget_stops_at_95_percent(tmp_path):
    clock = FakeClock()
    rl = limiter(tmp_path, clock, daily_limit=100)
    for _ in range(95):
        rl.acquire()
    assert rl.used_last_24h() == 95 and rl.remaining() == 0
    with pytest.raises(BudgetExhausted, match="95"):
        rl.acquire()
    assert rl.used_last_24h() == 95  # the refused request was not counted


def test_rate_limits_and_resilience__budget_survives_a_restart(tmp_path):
    clock = FakeClock()
    first = limiter(tmp_path, clock, daily_limit=20)
    for _ in range(19):
        first.acquire()
    second = limiter(tmp_path, clock, daily_limit=20)  # a new process reads the same state
    assert second.used_last_24h() == 19
    with pytest.raises(BudgetExhausted):
        second.acquire()


def test_rate_limits_and_resilience__budget_frees_up_after_24_hours(tmp_path):
    clock = FakeClock()
    rl = limiter(tmp_path, clock, daily_limit=20)
    for _ in range(19):
        rl.acquire()
    clock.now += 86_400 + 1
    assert rl.used_last_24h() == 0
    rl.acquire()


def test_rate_limits_and_resilience__corrupt_state_is_ignored(tmp_path):
    clock = FakeClock()
    (tmp_path / "state.json").write_text("{not json")
    rl = limiter(tmp_path, clock)
    rl.acquire()
    assert rl.used_last_24h() == 1


def test_rate_limits_and_resilience__checkpoint_roundtrip(tmp_path):
    cp = Checkpoints(tmp_path / "cp")
    assert cp.get("wind_actual_15m") is None
    cp.set("wind_actual_15m", utc(2025, 3, 1))
    assert cp.get("wind_actual_15m") == utc(2025, 3, 1)
    cp.set("wind_actual_15m", utc(2025, 4, 1))
    assert cp.get("wind_actual_15m") == utc(2025, 4, 1)
    assert cp.get("other") is None
    cp.clear("wind_actual_15m")
    assert cp.get("wind_actual_15m") is None


def test_rate_limits_and_resilience__checkpoint_needs_aware_time(tmp_path):
    from datetime import datetime

    with pytest.raises(ValueError, match="timezone-aware"):
        Checkpoints(tmp_path).set("k", datetime(2025, 1, 1))


def test_credentials__mask_shows_only_the_tail():
    assert mask("abcdef0123456789") == "****6789"
    assert mask("short") == "****"
    assert mask("") == "****"


def test_credentials__scrub_replaces_every_occurrence_and_ignores_tiny_values():
    text = "key=SECRET-VALUE-123 again SECRET-VALUE-123 and ab"
    assert "SECRET-VALUE-123" not in scrub(text, ["SECRET-VALUE-123", "ab", ""])
    assert scrub("ab cd", ["ab"]) == "ab cd"


def test_credentials__logging_filter_masks_messages_and_arguments(caplog):
    log = logging.getLogger("tuulivahti.test_mask")
    log.addFilter(MaskingFilter(["TOP-SECRET-KEY-0001"]))
    with caplog.at_level(logging.INFO, logger="tuulivahti.test_mask"):
        log.info("sent header %s", "TOP-SECRET-KEY-0001")
        log.info("inline TOP-SECRET-KEY-0001")
    assert "TOP-SECRET-KEY-0001" not in caplog.text
    assert "****0001" in caplog.text
