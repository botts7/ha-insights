"""Tests for UnavailableDeviceFixItDetector — v1.14.0.

Covers the four hours-stuck buckets (48-72 / 72-168 / 168-720 / 720+),
the skip rules (recent / wrong state / excluded domain / blocked /
registry-disabled / registry-hidden), and the payload structure
(integration deeplink, suggested actions, friendly_name).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from custom_components.ha_insights.detectors.base import DetectorContext
from custom_components.ha_insights.detectors.unavailable_device_fixit import (
    UnavailableDeviceFixItDetector,
    _suggested_actions,
)
from custom_components.ha_insights.insight import InsightKind


@pytest.fixture(autouse=True)
def _clear_since_cache():
    """Recorder answers are cached across scans; keep tests independent."""
    from custom_components.ha_insights.detectors import (
        unavailable_device_fixit as mod,
    )

    mod._SINCE_CACHE.clear()
    yield
    mod._SINCE_CACHE.clear()

# ---------- Fake HA state + registry --------------------------------


@dataclass
class _FakeState:
    entity_id: str
    state: str
    last_changed: datetime
    attributes: dict[str, Any] = field(default_factory=dict)


class _FakeStateMachine:
    def __init__(self, states: list[_FakeState]) -> None:
        self._states = states

    def async_all(self) -> list[_FakeState]:
        return list(self._states)


class _FakeHass:
    def __init__(self, states: list[_FakeState]) -> None:
        self.states = _FakeStateMachine(states)


def _ctx(
    states: list[_FakeState],
    blocked: frozenset[str] = frozenset(),
    iot_classes: dict[str, str] | None = None,
) -> DetectorContext:
    return DetectorContext(
        hass=_FakeHass(states),
        blocked_entities=blocked,
        iot_class_by_integration=iot_classes or {},
    )


def _state(
    eid: str,
    value: str,
    hours_ago: float,
    friendly: str | None = None,
) -> _FakeState:
    return _FakeState(
        entity_id=eid,
        state=value,
        last_changed=datetime.now(tz=UTC) - timedelta(hours=hours_ago),
        attributes={"friendly_name": friendly} if friendly else {},
    )


# ---------- Bucket / confidence tests -------------------------------


@pytest.mark.asyncio
async def test_recently_unavailable_not_flagged() -> None:
    """24h stuck is below the 48h threshold — fine."""
    states = [_state("sensor.kitchen_temp", "unavailable", hours_ago=24)]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert insights == []


@pytest.mark.asyncio
async def test_48_to_72_hours_emits_with_low_confidence() -> None:
    """Just over threshold — could still be a transient outage."""
    states = [
        _state("sensor.bathroom_temp", "unavailable", hours_ago=50, friendly="Bath Temp"),
    ]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert len(insights) == 1
    assert insights[0].kind == InsightKind.ANOMALY
    assert insights[0].confidence == pytest.approx(0.65)
    assert "Bath Temp" in insights[0].title


@pytest.mark.asyncio
async def test_72_to_168_hours_emits_with_medium_confidence() -> None:
    states = [_state("sensor.outdoor", "unavailable", hours_ago=100)]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert len(insights) == 1
    assert insights[0].confidence == pytest.approx(0.78)


@pytest.mark.asyncio
async def test_168_to_720_hours_emits_with_high_confidence() -> None:
    """1-4 weeks stuck."""
    states = [_state("binary_sensor.garage_door", "unavailable", hours_ago=400)]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert len(insights) == 1
    assert insights[0].confidence == pytest.approx(0.88)


@pytest.mark.asyncio
async def test_over_720_hours_emits_with_highest_confidence() -> None:
    """4+ weeks — almost certainly abandoned/broken."""
    states = [_state("sensor.attic_temp", "unavailable", hours_ago=800)]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert len(insights) == 1
    assert insights[0].confidence == pytest.approx(0.95)
    assert insights[0].payload["hours_unavailable"] == 800


@pytest.mark.asyncio
async def test_unknown_state_also_flagged() -> None:
    """`unknown` is treated the same as `unavailable` — both signal a
    diagnostic state that doesn't self-resolve."""
    states = [_state("sensor.basement", "unknown", hours_ago=100)]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert len(insights) == 1
    assert insights[0].payload["current_state"] == "unknown"


# ---------- Skip rules ----------------------------------------------


@pytest.mark.asyncio
async def test_healthy_state_not_flagged() -> None:
    states = [_state("sensor.living_room_temp", "21.5", hours_ago=200)]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert insights == []


@pytest.mark.asyncio
async def test_blocked_entity_not_flagged() -> None:
    states = [_state("sensor.private_one", "unavailable", hours_ago=100)]
    insights = await UnavailableDeviceFixItDetector().scan(
        _ctx(states, blocked=frozenset({"sensor.private_one"})),
    )
    assert insights == []


@pytest.mark.asyncio
async def test_excluded_domain_not_flagged() -> None:
    """Automations / scripts / scenes / zones / sun never have these
    states in a healthy install; flagging them is noise."""
    states = [
        _state("automation.broken_one", "unavailable", hours_ago=100),
        _state("script.broken_two", "unavailable", hours_ago=100),
        _state("scene.broken_three", "unavailable", hours_ago=100),
        _state("zone.broken_four", "unavailable", hours_ago=100),
        _state("sun.sun", "unknown", hours_ago=100),
    ]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert insights == []


@pytest.mark.asyncio
async def test_unknown_state_skipped_for_trigger_style_domains() -> None:
    """button / event / input_button / tag legitimately stay at
    "unknown" until the first trigger fires — flagging them as
    "unavailable for N days" is noise (Discussion #104)."""
    states = [
        _state("button.reboot_router", "unknown", hours_ago=200),
        _state("event.doorbell_pressed", "unknown", hours_ago=200),
        _state("input_button.dismiss_notif", "unknown", hours_ago=200),
        _state("tag.front_door_nfc", "unknown", hours_ago=200),
    ]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert insights == []


@pytest.mark.asyncio
async def test_unknown_state_skipped_for_image_domain() -> None:
    """Image entities use the `image_last_updated` timestamp as state;
    integrations that serve URL-based images without setting that
    property leave state at "unknown" indefinitely while the image
    works (Issue #112)."""
    states = [_state("image.windy_webcam_alps", "unknown", hours_ago=200)]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert insights == []


@pytest.mark.asyncio
async def test_unavailable_state_still_flagged_for_unknown_is_normal_domains() -> None:
    """"unknown" is normal for these domains, but explicit
    "unavailable" still means the integration is broken — flag it."""
    states = [
        _state("button.broken_reboot", "unavailable", hours_ago=200),
        _state("image.broken_webcam", "unavailable", hours_ago=200),
    ]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert len(insights) == 2


@pytest.mark.asyncio
async def test_unknown_state_skipped_for_last_used_timestamp_domains() -> None:
    """Conversation agents, STT, TTS, AI tasks, notify and wake word
    entities hold their last-used time as state: "unknown" until first
    use. A never-used OpenAI agent isn't a broken device."""
    states = [
        _state("conversation.openai_conversation", "unknown", hours_ago=200),
        _state("stt.openai_stt", "unknown", hours_ago=200),
        _state("tts.openai_tts", "unknown", hours_ago=200),
        _state("ai_task.openai_ai_task", "unknown", hours_ago=200),
        _state("notify.mobile_app_phone", "unknown", hours_ago=200),
        _state("wake_word.openwakeword", "unknown", hours_ago=200),
    ]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert insights == []


@pytest.mark.asyncio
async def test_unavailable_still_flagged_for_last_used_timestamp_domains() -> None:
    """An agent whose integration failed (bad key, no credit) goes
    "unavailable": still flagged."""
    states = [
        _state("conversation.openai_conversation", "unavailable", hours_ago=200),
        _state("tts.openai_tts", "unavailable", hours_ago=200),
    ]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert len(insights) == 2


# ---------- Payload structure ---------------------------------------


@pytest.mark.asyncio
async def test_payload_includes_diagnostic_fields() -> None:
    states = [_state("light.hallway", "unavailable", hours_ago=100, friendly="Hall Light")]
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert len(insights) == 1
    p = insights[0].payload
    assert p["kind"] == "unavailable_device_fixit"
    assert p["entity_id"] == "light.hallway"
    assert p["friendly_name"] == "Hall Light"
    assert p["current_state"] == "unavailable"
    assert p["hours_unavailable"] == 100
    assert p["threshold_hours"] == 48
    assert isinstance(p["suggested_actions"], list)
    assert len(p["suggested_actions"]) >= 3
    assert isinstance(p["observations"], list)
    assert p["observations"][0]["kind"] == "unavailable_duration"


@pytest.mark.asyncio
async def test_fingerprint_dedupes_repeat_scans() -> None:
    """Same entity in two scans should produce same insight id."""
    states = [_state("sensor.x", "unavailable", hours_ago=100)]
    first = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    second = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert first[0].id == second[0].id


# ---------- Suggested actions helper -------------------------------


def test_suggested_actions_cloud_integration() -> None:
    actions = _suggested_actions(
        domain="sensor",
        integration="nest",
        iot_class="cloud_push",
    )
    assert any("Cloud integration" in a for a in actions)
    assert any("nest" in a for a in actions)


def test_suggested_actions_local_integration() -> None:
    actions = _suggested_actions(
        domain="light",
        integration="zha",
        iot_class="local_push",
    )
    assert any("Local integration" in a for a in actions)
    assert any("zha" in a for a in actions)


def test_suggested_actions_device_tracker_gets_companion_hint() -> None:
    actions = _suggested_actions(
        domain="device_tracker",
        integration="mobile_app",
        iot_class="local_push",
    )
    assert any("Companion" in a for a in actions)


def test_suggested_actions_no_integration_falls_back_to_generic() -> None:
    actions = _suggested_actions(domain="sensor", integration=None, iot_class=None)
    assert any("[integration]" in a for a in actions)


def test_suggested_actions_always_includes_powered_check() -> None:
    actions = _suggested_actions(domain="sensor", integration="zha", iot_class="local_push")
    assert any("powered" in a.lower() for a in actions)


# ---------- v1.14.8 recorder-fallback path --------------------------


@pytest.mark.asyncio
async def test_recorder_fallback_rescues_post_restart_entity(
    monkeypatch,
) -> None:
    """Live last_changed is fresh (post-restart), but recorder shows
    the entity was non-unavailable >48h ago and unavailable ever since.
    Detector should USE the recorder timestamp and emit."""
    from custom_components.ha_insights.detectors import (
        unavailable_device_fixit as mod,
    )

    fresh_live_ts = datetime.now(tz=UTC) - timedelta(minutes=30)
    states = [
        _FakeState(
            entity_id="sensor.dead_for_weeks",
            state="unavailable",
            last_changed=fresh_live_ts,
            attributes={"friendly_name": "Dead For Weeks"},
        ),
    ]

    true_unavail_since = datetime.now(tz=UTC) - timedelta(days=10)

    async def _fake_recorder(_hass, eids, *, lookback_days, now):
        # Verify the helper got called with the right entity
        assert "sensor.dead_for_weeks" in eids
        return {"sensor.dead_for_weeks": true_unavail_since}, set()

    monkeypatch.setattr(mod, "_recorder_unavailable_since", _fake_recorder)
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))

    assert len(insights) == 1
    # 10 days * 24 hours = 240 hours → 720+ bucket would be 30 days,
    # so 168-720h bucket → 0.88 confidence.
    assert insights[0].confidence == pytest.approx(0.88)
    # 240 hours since recorder said it was last alive
    assert insights[0].payload["hours_unavailable"] == pytest.approx(240, abs=2)


@pytest.mark.asyncio
async def test_recorder_fallback_only_runs_for_suspect_entities(
    monkeypatch,
) -> None:
    """Entities whose live last_changed is already >48h ago do NOT
    need a recorder query; the helper is called only with the suspect
    set."""
    from custom_components.ha_insights.detectors import (
        unavailable_device_fixit as mod,
    )

    states = [
        _state("sensor.really_old", "unavailable", hours_ago=100),  # not suspect
        _state("sensor.fresh", "unavailable", hours_ago=10),  # suspect
    ]

    called_with: dict = {}

    async def _fake_recorder(_hass, eids, *, lookback_days, now):
        called_with["eids"] = list(eids)
        return {}, set()

    monkeypatch.setattr(mod, "_recorder_unavailable_since", _fake_recorder)
    await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert called_with["eids"] == ["sensor.fresh"]


@pytest.mark.asyncio
async def test_recorder_returns_nothing_falls_back_to_live(
    monkeypatch,
) -> None:
    """If the recorder helper returns an empty dict (no data, query
    failed, etc.), the detector uses the live last_changed value
    unchanged — old behaviour preserved."""
    from custom_components.ha_insights.detectors import (
        unavailable_device_fixit as mod,
    )

    states = [_state("sensor.fresh", "unavailable", hours_ago=10)]

    async def _fake_recorder(_hass, eids, *, lookback_days, now):
        return {}, set()

    monkeypatch.setattr(mod, "_recorder_unavailable_since", _fake_recorder)
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    # 10h < 48h cutoff, no recorder rescue → no emission
    assert insights == []


@pytest.mark.asyncio
async def test_recorder_says_recently_alive_does_not_emit(
    monkeypatch,
) -> None:
    """Live last_changed says fresh, recorder confirms the entity
    was alive ~12 hours ago (so it really only just went unavailable).
    Detector should NOT emit — entity isn't stuck yet."""
    from custom_components.ha_insights.detectors import (
        unavailable_device_fixit as mod,
    )

    states = [_state("sensor.recent_drop", "unavailable", hours_ago=2)]
    recent_good = datetime.now(tz=UTC) - timedelta(hours=12)

    async def _fake_recorder(_hass, eids, *, lookback_days, now):
        return {"sensor.recent_drop": recent_good}, set()

    monkeypatch.setattr(mod, "_recorder_unavailable_since", _fake_recorder)
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert insights == []


@pytest.mark.asyncio
async def test_uses_min_of_live_and_recorder_timestamps(
    monkeypatch,
) -> None:
    """When both timestamps disagree, prefer the older one (entity was
    unavailable for at least as long as the earliest evidence)."""
    from custom_components.ha_insights.detectors import (
        unavailable_device_fixit as mod,
    )

    # Live says 20h ago, recorder says 100h ago → use 100h
    live_ts = datetime.now(tz=UTC) - timedelta(hours=20)
    recorder_ts = datetime.now(tz=UTC) - timedelta(hours=100)
    states = [
        _FakeState(
            entity_id="sensor.x",
            state="unavailable",
            last_changed=live_ts,
        ),
    ]

    async def _fake_recorder(_hass, eids, *, lookback_days, now):
        return {"sensor.x": recorder_ts}, set()

    monkeypatch.setattr(mod, "_recorder_unavailable_since", _fake_recorder)
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert len(insights) == 1
    # 100h falls in 72-168 bucket → 0.78
    assert insights[0].confidence == pytest.approx(0.78)
    assert insights[0].payload["hours_unavailable"] == pytest.approx(100, abs=1)


# ---------- Lower bound when the recorder never saw it working --------


@pytest.mark.asyncio
async def test_recorder_lower_bound_says_at_least(monkeypatch) -> None:
    """The recorder only ever saw the entity unavailable, so its earliest
    row is a floor: the card says "at least", not an exact duration."""
    from custom_components.ha_insights.detectors import (
        unavailable_device_fixit as mod,
    )

    states = [_state("sensor.long_dead", "unavailable", hours_ago=1, friendly="Long Dead")]
    floor = datetime.now(tz=UTC) - timedelta(days=10, minutes=5)

    async def _fake_recorder(_hass, eids, *, lookback_days, now):
        return {"sensor.long_dead": floor}, {"sensor.long_dead"}

    monkeypatch.setattr(mod, "_recorder_unavailable_since", _fake_recorder)
    insights = await UnavailableDeviceFixItDetector().scan(_ctx(states))

    assert len(insights) == 1
    assert insights[0].title == "`Long Dead` unavailable for at least 10 days — diagnose connection"
    assert insights[0].payload["duration_is_lower_bound"] is True
    assert insights[0].confidence == pytest.approx(0.88)


@pytest.mark.asyncio
async def test_exact_duration_has_no_at_least() -> None:
    insights = await UnavailableDeviceFixItDetector().scan(
        _ctx([_state("sensor.x", "unavailable", hours_ago=100, friendly="X")])
    )
    assert insights[0].title == "`X` unavailable for 4 days — diagnose connection"
    assert insights[0].payload["duration_is_lower_bound"] is False


class _FakeRecorder:
    async def async_add_executor_job(self, func):
        return func()


def _patch_recorder(monkeypatch, rows_by_entity) -> None:
    import homeassistant.components.recorder as recorder_mod
    import homeassistant.components.recorder.history as history_mod

    def _fake_significant_states(_hass, start, end, entity_ids, **_kw):
        return {eid: rows_by_entity.get(eid, []) for eid in entity_ids}

    monkeypatch.setattr(recorder_mod, "get_instance", lambda _hass: _FakeRecorder())
    monkeypatch.setattr(history_mod, "get_significant_states", _fake_significant_states)


def _row(state: str, when: datetime) -> dict[str, Any]:
    return {"state": state, "last_changed": when.isoformat()}


@pytest.mark.asyncio
async def test_recorder_floor_is_earliest_row_not_window_start(monkeypatch) -> None:
    """A per-entity purge keeps only 3 days of an entity that's been
    dead for months. Claiming the full 14-day window would invent 11
    days of history; the floor is the earliest row the recorder has."""
    import asyncio

    from custom_components.ha_insights.detectors.unavailable_device_fixit import (
        _recorder_unavailable_since,
    )

    now = datetime.now(tz=UTC)
    earliest = now - timedelta(days=3)
    _patch_recorder(
        monkeypatch,
        {
            "sensor.purged": [
                _row("unavailable", earliest),
                _row("unavailable", now - timedelta(days=1)),
            ],
            "sensor.came_back": [
                _row("unavailable", now - timedelta(days=5)),
                _row("21.5", now - timedelta(days=4)),
                _row("unavailable", now - timedelta(days=2)),
            ],
        },
    )
    hass = _FakeHass([])
    hass.loop = asyncio.get_running_loop()

    since, lower_bounds = await _recorder_unavailable_since(
        hass, ["sensor.purged", "sensor.came_back"], lookback_days=14, now=now
    )

    assert since["sensor.purged"] == earliest
    # it worked from day 4 to day 2: unavailable since day 2
    assert since["sensor.came_back"] == now - timedelta(days=2)
    assert lower_bounds == {"sensor.purged"}


@pytest.mark.asyncio
async def test_recorder_counts_from_the_drop_not_the_last_reading(monkeypatch) -> None:
    """A sensor held one reading for 12 days, then dropped out 2 days
    ago (restarts since re-wrote "unavailable"). It's been unavailable
    for 2 days, not 12."""
    import asyncio

    from custom_components.ha_insights.detectors.unavailable_device_fixit import (
        _recorder_unavailable_since,
    )

    now = datetime.now(tz=UTC)
    dropped = now - timedelta(days=2)
    _patch_recorder(
        monkeypatch,
        {
            "sensor.steady": [
                _row("19.0", now - timedelta(days=12)),
                _row("unavailable", dropped),
                _row("unavailable", now - timedelta(hours=3)),
            ],
            # recorder hasn't written the drop yet: no answer, so the
            # caller uses the live last_changed
            "sensor.just_dropped": [_row("on", now - timedelta(days=6))],
        },
    )
    hass = _FakeHass([])
    hass.loop = asyncio.get_running_loop()

    since, lower_bounds = await _recorder_unavailable_since(
        hass, ["sensor.steady", "sensor.just_dropped"], lookback_days=14, now=now
    )

    assert since == {"sensor.steady": dropped}
    assert lower_bounds == set()


# ---------- Recorder answers are cached across scans ------------------


@pytest.mark.asyncio
async def test_recorder_answer_reused_while_state_unchanged(monkeypatch) -> None:
    """After a restart the recorder query can outrun the detector budget.
    The answer is cached per entity while its live state is unchanged,
    so the next scan doesn't ask again."""
    from custom_components.ha_insights.detectors import (
        unavailable_device_fixit as mod,
    )

    states = [_state("sensor.dead", "unavailable", hours_ago=1, friendly="Dead")]
    dead_since = datetime.now(tz=UTC) - timedelta(days=5)
    calls: list[list[str]] = []

    async def _fake_recorder(_hass, eids, *, lookback_days, now):
        calls.append(list(eids))
        return {"sensor.dead": dead_since}, set()

    monkeypatch.setattr(mod, "_recorder_unavailable_since", _fake_recorder)
    first = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    second = await UnavailableDeviceFixItDetector().scan(_ctx(states))
    assert calls == [["sensor.dead"]]
    assert [i.title for i in first] == [i.title for i in second]
    assert len(second) == 1

    # The entity's state changed (new last_changed): ask again.
    states2 = [_state("sensor.dead", "unavailable", hours_ago=0.5, friendly="Dead")]
    await UnavailableDeviceFixItDetector().scan(_ctx(states2))
    assert len(calls) == 2


def test_since_cache_keeps_only_real_answers_and_current_suspects() -> None:
    from custom_components.ha_insights.lib.unavailable_since_cache import (
        UnavailableSinceCache,
    )

    now = datetime.now(tz=UTC)
    cache = UnavailableSinceCache()
    live = {"a": now, "b": now, "c": now}
    cache.store(live, {"a": now - timedelta(days=3), "b": now - timedelta(days=20)}, {"b"})
    since, bounds, to_query = cache.split(live)
    assert set(since) == {"a", "b"} and bounds == {"b"}
    assert to_query == ["c"]  # no answer for c: asked again
    cache.split({"a": now})  # b and c no longer suspects
    assert len(cache) == 1
