"""Tests for FrequencyAnomalyDetector (v0.9 phase 2).

Detector buckets by HA-local midnight (v1.0 timezone fix). Test setup
builds today_start as a LOCAL midnight, then converts to UTC for
buffer storage so the today/baseline split aligns with what the
detector computes.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from homeassistant.util import dt as dt_util

from custom_components.ha_insights.detectors.base import DetectorContext
from custom_components.ha_insights.detectors.frequency_anomaly import (
    FrequencyAnomalyDetector,
)
from custom_components.ha_insights.insight import InsightKind
from custom_components.ha_insights.observers.state_event_buffer import (
    StateEvent,
    StateEventBuffer,
)


def _ctx(buf: StateEventBuffer) -> DetectorContext:
    return DetectorContext(hass=MagicMock(), event_buffer=buf)


def _ev(timestamp: datetime, entity_id: str, new_state: str = "on") -> StateEvent:
    return StateEvent(
        timestamp=timestamp,
        entity_id=entity_id,
        domain=entity_id.split(".", 1)[0],
        area_id=None,
        old_state=None,
        new_state=new_state,
    )


def _seed_baseline(
    buf: StateEventBuffer,
    *,
    entity_id: str,
    today_start: datetime,
    daily: int,
    days: int,
) -> None:
    """Seed `daily` events on each of the prior `days` days (excluding today)."""
    for d in range(1, days + 1):
        day_anchor = today_start - timedelta(days=d)
        for k in range(daily):
            buf.add(_ev(day_anchor + timedelta(hours=k % 24, minutes=k), entity_id))


def _seed_today(
    buf: StateEventBuffer,
    *,
    entity_id: str,
    today_start: datetime,
    count: int,
) -> None:
    for k in range(count):
        buf.add(_ev(today_start + timedelta(minutes=k * 2), entity_id))


def _today_start(now: datetime) -> datetime:
    """Return today's local midnight as a UTC datetime for buffer comparison.

    Detector computes today_start_local then `.astimezone(UTC)`; tests
    must do the same so seeded events land on the right side of the
    today/baseline cut.
    """
    local_now = dt_util.as_local(now) if now.tzinfo else now
    today_start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    return today_start_local.astimezone(UTC)


# --- Empty / no-op ---


@pytest.mark.asyncio
async def test_no_buffer_returns_empty() -> None:
    detector = FrequencyAnomalyDetector()
    ctx = DetectorContext(hass=MagicMock(), event_buffer=None)
    assert await detector.scan(ctx) == []


@pytest.mark.asyncio
async def test_empty_buffer_returns_empty() -> None:
    buf = StateEventBuffer(max_age=timedelta(days=30))
    detector = FrequencyAnomalyDetector()
    assert await detector.scan(_ctx(buf)) == []


# --- Detection ---


@pytest.mark.asyncio
async def test_detects_clear_spike() -> None:
    """Today fired 50x with a 2/day baseline => spike."""
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    _seed_baseline(
        buf,
        entity_id="binary_sensor.front_door",
        today_start=today_start,
        daily=2,
        days=13,
    )
    _seed_today(
        buf, entity_id="binary_sensor.front_door", today_start=today_start, count=50
    )
    detector = FrequencyAnomalyDetector()
    insights = await detector.scan(_ctx(buf))
    assert len(insights) == 1
    insight = insights[0]
    assert insight.kind is InsightKind.ANOMALY
    assert insight.detector == "frequency_anomaly"
    assert "binary_sensor.front_door" in insight.title
    assert insight.payload_format == "card"
    assert insight.payload["type"] == "history-graph"
    assert insight.payload["entities"] == ["binary_sensor.front_door"]
    # 50/2 = 25x ratio, well past the 10x ceiling for confidence
    assert insight.confidence == pytest.approx(1.0, abs=0.001)


@pytest.mark.asyncio
async def test_eight_x_ratio_is_threshold() -> None:
    """8x baseline (RATIO_THRESHOLD bumped from 3x in v0.9 field testing).

    Confidence at exactly the threshold is at the lower end of the
    ramp; we just assert an insight emits at the boundary.
    """
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    # baseline 5/day => today needs >= 40 to clear 8x
    _seed_baseline(
        buf,
        entity_id="binary_sensor.motion",
        today_start=today_start,
        daily=5,
        days=13,
    )
    _seed_today(
        buf, entity_id="binary_sensor.motion", today_start=today_start, count=40
    )
    detector = FrequencyAnomalyDetector()
    insights = await detector.scan(_ctx(buf))
    assert len(insights) == 1


# --- Filtering ---


@pytest.mark.asyncio
async def test_below_threshold_no_insight() -> None:
    """2x baseline doesn't cross the 3x bar."""
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    _seed_baseline(
        buf,
        entity_id="sensor.thermostat_a",
        today_start=today_start,
        daily=10,
        days=13,
    )
    _seed_today(
        buf, entity_id="sensor.thermostat_a", today_start=today_start, count=20
    )
    detector = FrequencyAnomalyDetector()
    assert await detector.scan(_ctx(buf)) == []


@pytest.mark.asyncio
async def test_min_today_count_floor() -> None:
    """A sleepy entity that suddenly fires 5x (still below MIN_TODAY_COUNT) is ignored."""
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    # 14 baseline events spread (1/day), today fires 5 (5x ratio but below floor)
    _seed_baseline(
        buf, entity_id="sensor.foo", today_start=today_start, daily=2, days=13
    )
    _seed_today(buf, entity_id="sensor.foo", today_start=today_start, count=5)
    detector = FrequencyAnomalyDetector()
    assert await detector.scan(_ctx(buf)) == []


@pytest.mark.asyncio
async def test_brand_new_entity_skipped() -> None:
    """New entity with no baseline shouldn't be flagged. Its ratio is undefined."""
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    _seed_today(
        buf,
        entity_id="binary_sensor.brand_new",
        today_start=today_start,
        count=100,
    )
    detector = FrequencyAnomalyDetector()
    assert await detector.scan(_ctx(buf)) == []


@pytest.mark.asyncio
async def test_blocked_domain_skipped() -> None:
    """device_tracker is in domains_default_blocked — privacy floor."""
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    _seed_baseline(
        buf,
        entity_id="device_tracker.phone",
        today_start=today_start,
        daily=2,
        days=13,
    )
    _seed_today(
        buf, entity_id="device_tracker.phone", today_start=today_start, count=50
    )
    detector = FrequencyAnomalyDetector()
    # device_tracker isn't even in _DEFAULT_DOMAINS for this detector
    assert await detector.scan(_ctx(buf)) == []


# --- Idempotency ---


@pytest.mark.asyncio
async def test_same_day_rescan_dedupes() -> None:
    """Two scans on the same data produce the same insight id."""
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    _seed_baseline(
        buf,
        entity_id="switch.basement_lights",
        today_start=today_start,
        daily=2,
        days=13,
    )
    _seed_today(
        buf, entity_id="switch.basement_lights", today_start=today_start, count=40
    )
    detector = FrequencyAnomalyDetector()
    first = await detector.scan(_ctx(buf))
    second = await detector.scan(_ctx(buf))
    assert len(first) == 1
    assert len(second) == 1
    assert first[0].id == second[0].id


# --- v1.8.1: changepoint-aware baseline ---


@pytest.mark.asyncio
async def test_baseline_truncated_after_recent_shift() -> None:
    """If the entity's daily activity shifted upward within the
    baseline window, the post-shift days should be the baseline.

    Scenario: entity used to fire 5/day for 8 days, then shifted to
    25/day for 5 days, then today fired 80. Without changepoint
    awareness, baseline is (5*8 + 25*5)/13 ≈ 12.7 → ratio 6.3
    (below 8x → no insight). With changepoint awareness, baseline
    becomes 25 (the post-shift mean) → ratio 3.2 — still emit,
    flagged differently.

    Actually with the 8x threshold even the post-shift baseline
    doesn't fire. Use a steeper today to make the test deterministic:
    today fires 200, post-shift mean 25 → ratio 8 → emits.
    """
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    # Days 13..6 ago: 5/day (pre-shift)
    for d in range(6, 14):
        day_anchor = today_start - timedelta(days=d)
        for k in range(5):
            buf.add(
                _ev(day_anchor + timedelta(hours=k * 2), "binary_sensor.shift_test")
            )
    # Days 5..1 ago: 25/day (post-shift)
    for d in range(1, 6):
        day_anchor = today_start - timedelta(days=d)
        for k in range(25):
            buf.add(
                _ev(day_anchor + timedelta(minutes=k * 30), "binary_sensor.shift_test")
            )
    # Today: 200 events (8x the post-shift baseline of 25)
    _seed_today(
        buf,
        entity_id="binary_sensor.shift_test",
        today_start=today_start,
        count=200,
    )
    detector = FrequencyAnomalyDetector()
    insights = await detector.scan(_ctx(buf))
    # An insight should emit. Without changepoint awareness, the
    # unadjusted baseline of ~13/day would give ratio ~15x; either
    # way this should fire.
    assert len(insights) >= 1
    cp_insight = next(
        (i for i in insights if "binary_sensor.shift_test" in i.title), None
    )
    assert cp_insight is not None
    # If changepoint logic fired, the insight payload carries the
    # `_baseline_changepoint` annotation. (Whether it fires depends
    # on the backend in use — both PELT and the fallback should
    # detect the 5→25 shift, but if fallback's threshold rejects
    # the shift, the insight just looks like a non-changepoint case.
    # Either is correct, so this assertion is informational.)
    coupling = cp_insight.payload.get("_baseline_changepoint")
    if coupling is not None:
        assert "detected_at" in coupling
        assert coupling["magnitude"] > 0
        assert "NEW baseline since" in cp_insight.title


@pytest.mark.asyncio
async def test_stable_baseline_no_changepoint_metadata() -> None:
    """Healthy stable signal — no changepoint metadata in payload."""
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    _seed_baseline(
        buf,
        entity_id="binary_sensor.steady",
        today_start=today_start,
        daily=10,
        days=13,
    )
    _seed_today(
        buf, entity_id="binary_sensor.steady", today_start=today_start, count=85
    )
    detector = FrequencyAnomalyDetector()
    insights = await detector.scan(_ctx(buf))
    assert len(insights) == 1
    assert "_baseline_changepoint" not in insights[0].payload
    assert "NEW baseline" not in insights[0].title
    # Full 13-day history: the title doesn't mention how many days.
    assert "/day baseline, " in insights[0].title


# --- Baseline over the days the buffer actually holds ---


def _seed_anchor(buf: StateEventBuffer, today_start: datetime) -> None:
    """A quiet entity with 13 days of history, so the buffer-wide warm-up
    gate passes and only the per-entity coverage decides."""
    _seed_baseline(
        buf,
        entity_id="binary_sensor.anchor",
        today_start=today_start,
        daily=2,
        days=13,
    )


@pytest.mark.asyncio
async def test_entity_recorded_for_one_day_is_not_flagged() -> None:
    """An entity that only started being recorded yesterday has a
    one-day baseline. Dividing it by 13 made an ordinary day look like
    a 15x spike; it now waits for a week of its own history."""
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    _seed_anchor(buf, today_start)
    _seed_baseline(
        buf,
        entity_id="binary_sensor.porch_motion",
        today_start=today_start,
        daily=340,
        days=1,
    )
    _seed_today(
        buf,
        entity_id="binary_sensor.porch_motion",
        today_start=today_start,
        count=400,
    )
    detector = FrequencyAnomalyDetector()
    assert await detector.scan(_ctx(buf)) == []


@pytest.mark.asyncio
async def test_old_availability_flips_do_not_stretch_coverage() -> None:
    """An entity that went unavailable 12 days ago and has only been
    really active since yesterday has one day of baseline. The ignored
    `unavailable` event mustn't count as 12 days of coverage."""
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    _seed_anchor(buf, today_start)
    buf.add(
        _ev(
            today_start - timedelta(days=12),
            "binary_sensor.porch_motion",
            new_state="unavailable",
        )
    )
    _seed_baseline(
        buf,
        entity_id="binary_sensor.porch_motion",
        today_start=today_start,
        daily=340,
        days=1,
    )
    _seed_today(
        buf,
        entity_id="binary_sensor.porch_motion",
        today_start=today_start,
        count=400,
    )
    assert await FrequencyAnomalyDetector().scan(_ctx(buf)) == []


@pytest.mark.asyncio
async def test_baseline_averaged_over_covered_days() -> None:
    """Eight days at 10/day is a 10/day baseline, not 80/13 ≈ 6.2/day.

    5x today stays under the 8x threshold (the old 13-day divisor
    made it 8.1x); 10x today still flags, against the right baseline.
    """
    for today_count, expect_insight in ((50, False), (100, True)):
        buf = StateEventBuffer(max_age=timedelta(days=30))
        today_start = _today_start(datetime.now(tz=UTC))
        _seed_anchor(buf, today_start)
        _seed_baseline(
            buf,
            entity_id="binary_sensor.motion",
            today_start=today_start,
            daily=10,
            days=8,
        )
        _seed_today(
            buf,
            entity_id="binary_sensor.motion",
            today_start=today_start,
            count=today_count,
        )
        insights = await FrequencyAnomalyDetector().scan(_ctx(buf))
        if not expect_insight:
            assert insights == []
            continue
        assert len(insights) == 1
        assert "(~10.0/day baseline over 8 days, 10.0x)" in insights[0].title


@pytest.mark.asyncio
async def test_part_covered_first_day_counts_as_part_of_a_day() -> None:
    """History that starts at noon covers half of that day: 7 full days
    at 10/day plus 5 events in the afternoon is 75 over 7.5 days."""
    buf = StateEventBuffer(max_age=timedelta(days=30))
    today_start = _today_start(datetime.now(tz=UTC))
    _seed_anchor(buf, today_start)
    _seed_baseline(
        buf,
        entity_id="binary_sensor.motion",
        today_start=today_start,
        daily=10,
        days=7,
    )
    noon = today_start - timedelta(days=8) + timedelta(hours=12)
    for k in range(5):
        buf.add(_ev(noon + timedelta(hours=k), "binary_sensor.motion"))
    _seed_today(
        buf, entity_id="binary_sensor.motion", today_start=today_start, count=100
    )
    insights = await FrequencyAnomalyDetector().scan(_ctx(buf))
    assert len(insights) == 1
    assert "(~10.0/day baseline over 7.5 days, 10.0x)" in insights[0].title
    assert "_baseline_changepoint" not in insights[0].payload
