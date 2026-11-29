"""Tests for LocationProposalDetector — inherited device area (#116)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.ha_insights.detectors.base import DetectorContext
from custom_components.ha_insights.detectors.location_proposal import (
    LocationProposalDetector,
)
from custom_components.ha_insights.observers.state_event_buffer import (
    StateEvent,
    StateEventBuffer,
)

_SIBLINGS = ("sensor.bath_temp_a", "sensor.bath_temp_b")
_CANDIDATE = "sensor.vanity_heat_index"


def _seed(buf: StateEventBuffer, eids: tuple[str, ...]) -> None:
    base = datetime.now(tz=UTC) - timedelta(days=5)
    for i in range(120):
        ts = base + timedelta(minutes=i * 30)
        val = str(20.0 + (i % 24) * 0.2)
        for eid in eids:
            buf.add(
                StateEvent(
                    timestamp=ts,
                    entity_id=eid,
                    domain="sensor",
                    area_id=None,
                    old_state="0",
                    new_state=val,
                )
            )


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    candidate_area: str | None,
    candidate_device: str | None,
    device_area: dict[str, str | None],
) -> list:
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    entries = {
        eid: SimpleNamespace(area_id="bathroom", device_id=None) for eid in _SIBLINGS
    }
    entries[_CANDIDATE] = SimpleNamespace(
        area_id=candidate_area, device_id=candidate_device
    )
    e_reg = MagicMock()
    e_reg.async_get = entries.get
    d_reg = MagicMock()
    d_reg.devices = {
        dev_id: SimpleNamespace(id=dev_id, area_id=area)
        for dev_id, area in device_area.items()
    }
    a_reg = MagicMock()
    a_reg.async_get_area = lambda aid: SimpleNamespace(name=aid.title())
    monkeypatch.setattr(er, "async_get", lambda _h: e_reg)
    monkeypatch.setattr(dr, "async_get", lambda _h: d_reg)
    monkeypatch.setattr(ar, "async_get", lambda _h: a_reg)

    buf = StateEventBuffer()
    _seed(buf, (*_SIBLINGS, _CANDIDATE))
    hass = MagicMock()
    hass.states.get = lambda _eid: SimpleNamespace(
        attributes={"device_class": "temperature"}
    )
    ctx = DetectorContext(hass=hass, event_buffer=buf)
    return await LocationProposalDetector().scan(ctx)


async def test_unassigned_entity_on_unassigned_device_gets_proposal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = await _run(
        monkeypatch,
        candidate_area=None,
        candidate_device="dev_vanity",
        device_area={"dev_vanity": None},
    )
    assert [i.fingerprint["entity_id"] for i in out] == [_CANDIDATE]


async def test_entity_inheriting_device_area_gets_no_proposal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#116: the device is in the bathroom, the entity has no override,
    HA shows it in the bathroom. No proposal."""
    out = await _run(
        monkeypatch,
        candidate_area=None,
        candidate_device="dev_vanity",
        device_area={"dev_vanity": "bathroom"},
    )
    assert out == []
