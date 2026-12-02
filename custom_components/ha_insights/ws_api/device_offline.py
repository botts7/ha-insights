"""WS handler for the per-device "offline on purpose" flag (#116 follow-up).

The user unplugged a device but is keeping it in HA. While flagged,
offline-type detectors skip it; the next scan after it comes back
online clears the flag (see lib/offline_expected.py and the scan
pipeline). Stored in the config entry options under
``CONF_OFFLINE_EXPECTED_DEVICES``, which is an auto-managed key, so
toggling it does not reload the integration.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components import websocket_api

from ..const import DOMAIN
from ._helpers import _require_admin

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


def _offline_expected_set(entry) -> set[str]:
    """Read the current offline-on-purpose device set."""
    from ..config_flow import CONF_OFFLINE_EXPECTED_DEVICES

    raw = entry.options.get(CONF_OFFLINE_EXPECTED_DEVICES, [])
    if not isinstance(raw, list | tuple | set):
        return set()
    return {d for d in raw if isinstance(d, str)}


def _save_offline_expected(hass: HomeAssistant, entry, devices: set[str]) -> None:
    from ..config_flow import CONF_OFFLINE_EXPECTED_DEVICES

    merged = dict(entry.options)
    merged[CONF_OFFLINE_EXPECTED_DEVICES] = sorted(devices)
    hass.config_entries.async_update_entry(entry, options=merged)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "home_insights/set_device_offline_expected",
        vol.Required("device_id"): str,
        vol.Required("expected"): bool,
    }
)
@websocket_api.async_response
async def ws_set_device_offline_expected(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Flag or unflag a device as offline on purpose. Admin-only,
    idempotent. Returns the updated set."""
    if not _require_admin(hass, connection, msg):
        return
    entries = hass.config_entries.async_entries(DOMAIN)
    if not entries:
        connection.send_error(msg["id"], "no_entry", "No HA Insights entry")
        return
    entry = entries[0]
    devices = _offline_expected_set(entry)
    if msg["expected"]:
        devices.add(msg["device_id"])
    else:
        devices.discard(msg["device_id"])
    _save_offline_expected(hass, entry, devices)
    connection.send_result(msg["id"], {"offline_expected_devices": sorted(devices)})


__all__ = [
    "_offline_expected_set",
    "_save_offline_expected",
    "ws_set_device_offline_expected",
]
