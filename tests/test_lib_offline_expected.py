"""Tests for lib/offline_expected — devices unplugged on purpose (#116 follow-up)."""
from __future__ import annotations

from types import SimpleNamespace

from custom_components.ha_insights.lib.offline_expected import (
    OFFLINE_DETECTORS,
    devices_back_online,
    filter_offline_insights,
    is_back_online,
)


def test_all_unavailable_is_not_back() -> None:
    assert not is_back_online(["unavailable"] * 5)


def test_majority_available_is_back() -> None:
    assert is_back_online(["22.1", "on", "unavailable"])


def test_merged_router_tracker_cannot_outvote_dark_device() -> None:
    """ESPHome device with a live router device_tracker merged in (v1.24.1)."""
    assert not is_back_online(["home"] + ["unavailable"] * 8)


def test_one_broken_sensor_does_not_block_return() -> None:
    assert is_back_online(["on", "21.0", "55", "unavailable"])


def test_unknown_and_missing_are_ignored() -> None:
    assert not is_back_online(["unknown", None, ""])
    assert is_back_online(["unknown", "on"])


def test_tie_is_not_back() -> None:
    assert not is_back_online(["on", "unavailable"])


def test_devices_back_online_skips_deleted_devices() -> None:
    back = devices_back_online(
        {"dev_back", "dev_dark", "dev_deleted"},
        {"dev_back": ["on", "on"], "dev_dark": ["unavailable"]},
    )
    assert back == {"dev_back"}


def _ins(detector: str, eid: str) -> SimpleNamespace:
    return SimpleNamespace(
        detector=detector, fingerprint={"entity_id": eid}, payload={}
    )


def test_filter_only_drops_offline_detectors_on_flagged_devices() -> None:
    device_of = {"sensor.esp_temp": "dev_esp", "sensor.other": "dev_other"}
    offline = next(iter(OFFLINE_DETECTORS))
    a = _ins(offline, "sensor.esp_temp")
    b = _ins("schedule", "sensor.esp_temp")
    c = _ins(offline, "sensor.other")
    kept, suppressed = filter_offline_insights(
        [a, b, c], frozenset({"dev_esp"}), device_of
    )
    assert suppressed == [a]
    assert kept == [b, c]


def test_filter_noop_without_flags() -> None:
    a = _ins("unavailable_device_fixit", "sensor.x")
    assert filter_offline_insights([a], frozenset(), {}) == ([a], [])
