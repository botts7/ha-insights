"""Recorder-depth probes pass entity_ids.

Current HA's `get_significant_states` raises ValueError("entity_ids
must be provided") when given None, and HA's recorder logs that at
ERROR before the probe's own except can swallow it. Both probes
(audit rollup, recorder_status WS) passed None, so every run logged an
error and reported the depth as unknown.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from custom_components.ha_insights.audit.rollup import _probe_recorder_oldest_ts
from custom_components.ha_insights.ws_api import ws_recorder_status

_RETAINED_DAYS = 30


class _FakeRecorder:
    keep_days = 10

    async def async_add_executor_job(self, func, *args):
        return func(*args)


class _FakeStates:
    def __init__(self, entity_ids: list[str]) -> None:
        self._ids = entity_ids

    def async_entity_ids(self) -> list[str]:
        return list(self._ids)


class _FakeConfigEntries:
    def async_entries(self, _domain):
        return []


class _FakeHass:
    def __init__(self, entity_ids: list[str]) -> None:
        self.states = _FakeStates(entity_ids)
        self.config_entries = _FakeConfigEntries()


def _patch_recorder(monkeypatch, recorded: set[str] | None = None) -> list[Any]:
    """Fake recorder that behaves like current HA: None is an error,
    and data exists back to _RETAINED_DAYS for the ``recorded``
    entities (default: every entity)."""
    import homeassistant.components.recorder as recorder_mod
    import homeassistant.components.recorder.history as history_mod

    calls: list[Any] = []

    def _fake_significant_states(_hass, start, end, entity_ids, **_kw):
        calls.append(entity_ids)
        if not entity_ids:
            raise ValueError("entity_ids must be provided")
        age = datetime.now(tz=UTC) - start
        if age > timedelta(days=_RETAINED_DAYS, hours=1):
            return {}
        return {
            eid: [{"state": "on"}]
            for eid in entity_ids
            if recorded is None or eid in recorded
        }

    monkeypatch.setattr(recorder_mod, "get_instance", lambda _hass: _FakeRecorder())
    monkeypatch.setattr(history_mod, "get_significant_states", _fake_significant_states)
    return calls


@pytest.mark.asyncio
async def test_rollup_probe_passes_entity_ids(monkeypatch) -> None:
    calls = _patch_recorder(monkeypatch)
    oldest_ts = await _probe_recorder_oldest_ts(_FakeHass(["sensor.a", "light.b"]))

    assert calls and all(c == ["sensor.a", "light.b"] for c in calls)
    assert oldest_ts is not None
    age_days = (datetime.now(tz=UTC).timestamp() - oldest_ts) / 86400
    assert _RETAINED_DAYS <= age_days < _RETAINED_DAYS + 1


@pytest.mark.asyncio
async def test_rollup_probe_with_no_entities_does_not_query(monkeypatch) -> None:
    calls = _patch_recorder(monkeypatch)
    assert await _probe_recorder_oldest_ts(_FakeHass([])) is None
    assert calls == []


class _FakeConnection:
    def __init__(self) -> None:
        self.results: list[dict] = []

    def send_result(self, _msg_id, result) -> None:
        self.results.append(result)

    def send_error(self, _msg_id, code, message) -> None:
        raise AssertionError(f"send_error {code}: {message}")


@pytest.mark.asyncio
async def test_recorder_status_probe_passes_entity_ids(monkeypatch) -> None:
    calls = _patch_recorder(monkeypatch)
    conn = _FakeConnection()
    await ws_recorder_status.__wrapped__(
        _FakeHass(["sensor.a"]), conn, {"id": 1, "type": "home_insights/recorder_status"}
    )

    assert calls and all(c == ["sensor.a"] for c in calls)
    assert conn.results[0]["oldest_record_age_days"] == _RETAINED_DAYS


_MANY = [f"sensor.s{i:03d}" for i in range(450)]


@pytest.mark.asyncio
async def test_rollup_probe_batches_and_finds_data_in_a_later_batch(monkeypatch) -> None:
    """Large installs: no query carries more than 200 IDs, and data held
    only by an entity in the last batch still counts."""
    calls = _patch_recorder(monkeypatch, recorded={"sensor.s440"})
    oldest_ts = await _probe_recorder_oldest_ts(_FakeHass(_MANY))

    assert max(len(c) for c in calls) <= 200
    assert oldest_ts is not None
    age_days = (datetime.now(tz=UTC).timestamp() - oldest_ts) / 86400
    assert _RETAINED_DAYS <= age_days < _RETAINED_DAYS + 1


@pytest.mark.asyncio
async def test_recorder_status_probe_batches_and_stops_early(monkeypatch) -> None:
    """Inside retention the first batch answers, so one query per depth;
    only the first depth past retention walks every batch."""
    calls = _patch_recorder(monkeypatch)
    conn = _FakeConnection()
    await ws_recorder_status.__wrapped__(
        _FakeHass(_MANY), conn, {"id": 1, "type": "home_insights/recorder_status"}
    )

    assert conn.results[0]["oldest_record_age_days"] == _RETAINED_DAYS
    assert max(len(c) for c in calls) <= 200
    depths_with_data = 5  # 1, 3, 7, 14, 30 days
    assert len(calls) == depths_with_data + 3  # + all 3 batches at 60 days
