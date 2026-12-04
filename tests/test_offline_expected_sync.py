"""Tests for detectors/offline_expected_sync (#116 follow-up)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.ha_insights.config_flow import CONF_OFFLINE_EXPECTED_DEVICES
from custom_components.ha_insights.detectors.offline_expected_sync import (
    sync_offline_expected,
)


def _setup(monkeypatch: pytest.MonkeyPatch, states: dict[str, dict[str, str]]):
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    d_reg = MagicMock()
    d_reg.async_get = lambda did: SimpleNamespace(id=did) if did in states else None
    monkeypatch.setattr(dr, "async_get", lambda _h: d_reg)
    monkeypatch.setattr(er, "async_get", lambda _h: MagicMock())
    monkeypatch.setattr(
        er,
        "async_entries_for_device",
        lambda _reg, did: [
            SimpleNamespace(entity_id=eid, disabled_by=None) for eid in states.get(did, {})
        ],
    )
    flat = {eid: st for dev in states.values() for eid, st in dev.items()}
    hass = MagicMock()
    hass.states.get = lambda eid: SimpleNamespace(state=flat[eid]) if eid in flat else None
    return hass


def _entry(devices: list[str]) -> MagicMock:
    entry = MagicMock()
    entry.options = {CONF_OFFLINE_EXPECTED_DEVICES: devices}
    return entry


def test_device_back_online_is_unflagged(monkeypatch: pytest.MonkeyPatch) -> None:
    hass = _setup(
        monkeypatch,
        {
            "dev_back": {"sensor.a": "21.0", "sensor.b": "on"},
            "dev_dark": {"sensor.c": "unavailable", "device_tracker.d": "home",
                         "sensor.e": "unavailable"},
        },
    )
    entry = _entry(["dev_back", "dev_dark", "dev_deleted"])
    remaining = sync_offline_expected(hass, entry)
    assert remaining == frozenset({"dev_dark", "dev_deleted"})
    saved = hass.config_entries.async_update_entry.call_args.kwargs["options"]
    assert saved[CONF_OFFLINE_EXPECTED_DEVICES] == ["dev_dark", "dev_deleted"]


def test_nothing_back_saves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    hass = _setup(monkeypatch, {"dev_dark": {"sensor.c": "unavailable"}})
    assert sync_offline_expected(hass, _entry(["dev_dark"])) == frozenset({"dev_dark"})
    hass.config_entries.async_update_entry.assert_not_called()


def test_no_flags_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    hass = _setup(monkeypatch, {})
    assert sync_offline_expected(hass, _entry([])) == frozenset()
