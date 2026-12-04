"""setup_quality counts entities that inherit their device's area (#116 class of bug)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.ha_insights.detectors import setup_quality as sq


def _ctx(monkeypatch: pytest.MonkeyPatch, entities: list[SimpleNamespace]):
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    e_reg = MagicMock()
    e_reg.entities = {e.entity_id: e for e in entities}
    d_reg = MagicMock()
    d_reg.devices = {
        "dev_bath": SimpleNamespace(id="dev_bath", area_id="bathroom"),
        "dev_none": SimpleNamespace(id="dev_none", area_id=None),
    }
    a_reg = MagicMock()
    a_reg.async_list_areas = lambda: [
        SimpleNamespace(id="bathroom", name="Bathroom"),
        SimpleNamespace(id="kitchen", name="Kitchen"),
    ]
    monkeypatch.setattr(er, "async_get", lambda _h: e_reg)
    monkeypatch.setattr(dr, "async_get", lambda _h: d_reg)
    monkeypatch.setattr(ar, "async_get", lambda _h: a_reg)
    hass = MagicMock()
    hass.states.get = lambda _eid: SimpleNamespace(
        attributes={"device_class": "temperature"}
    )
    return SimpleNamespace(hass=hass)


def _ent(eid: str, area: str | None, device: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        entity_id=eid, area_id=area, device_id=device, disabled_by=None, hidden_by=None
    )


def test_inherited_device_area_counts_for_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(
        monkeypatch,
        [
            _ent("sensor.bath_temp", None, "dev_bath"),  # inherits bathroom
            _ent("sensor.kitchen_temp", "kitchen", None),  # own area
            _ent("sensor.loose_temp", None, "dev_none"),  # unassigned
        ],
    )
    assert sq._device_class_areas(ctx, frozenset({"temperature"})) == (2, 2)
    ok, detail = sq._has_multi_temp_per_class(ctx)
    assert ok, detail


def test_area_coverage_counts_inherited(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(
        monkeypatch,
        [
            _ent("sensor.a", None, "dev_bath"),
            _ent("sensor.b", None, "dev_none"),
        ],
    )
    ok, detail = sq._has_area_coverage(ctx)
    assert ok and detail.startswith("1/2"), detail
