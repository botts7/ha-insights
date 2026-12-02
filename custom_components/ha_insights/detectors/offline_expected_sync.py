"""Scan-time sync for the "offline on purpose" device flag (#116 follow-up).

HA glue around the pure rules in lib/offline_expected.py: read each
flagged device's entity states, un-flag the devices that are back
online, and return the set still flagged for this scan. Bounded work
(only flagged devices are touched), so it runs inline on the loop.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..lib.offline_expected import devices_back_online

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


def sync_offline_expected(hass: HomeAssistant, entry: ConfigEntry) -> frozenset[str]:
    """Clear flags for devices that came back; return the remaining set."""
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    from ..ws_api.device_offline import _offline_expected_set, _save_offline_expected

    flagged = _offline_expected_set(entry)
    if not flagged:
        return frozenset()
    d_reg = dr.async_get(hass)
    e_reg = er.async_get(hass)
    states_by_device: dict[str, list[str | None]] = {}
    for device_id in flagged:
        if d_reg.async_get(device_id) is None:
            continue  # deleted from HA; leave the flag for the user to see
        states: list[str | None] = []
        for ent in er.async_entries_for_device(e_reg, device_id):
            if ent.disabled_by:
                continue
            state = hass.states.get(ent.entity_id)
            states.append(state.state if state is not None else None)
        states_by_device[device_id] = states
    back = devices_back_online(flagged, states_by_device)
    if back:
        _LOGGER.info(
            "HA Insights: %d device(s) flagged offline-on-purpose are back "
            "online; resuming offline alerts for them",
            len(back),
        )
        flagged -= back
        _save_offline_expected(hass, entry, flagged)
    return frozenset(flagged)
