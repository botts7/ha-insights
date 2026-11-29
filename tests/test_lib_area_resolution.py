"""Tests for lib/area_resolution — inherited device area (#116)."""
from __future__ import annotations

from custom_components.ha_insights.lib.area_resolution import effective_area_id

_DEVICE_AREA = {"dev_vanity": "bathroom", "dev_none": None}


def test_entity_override_wins() -> None:
    assert effective_area_id("kitchen", "dev_vanity", _DEVICE_AREA) == "kitchen"


def test_inherits_device_area() -> None:
    assert effective_area_id(None, "dev_vanity", _DEVICE_AREA) == "bathroom"


def test_device_without_area_is_unassigned() -> None:
    assert effective_area_id(None, "dev_none", _DEVICE_AREA) is None


def test_no_device_is_unassigned() -> None:
    assert effective_area_id(None, None, _DEVICE_AREA) is None


def test_unknown_device_is_unassigned() -> None:
    assert effective_area_id(None, "dev_missing", _DEVICE_AREA) is None
