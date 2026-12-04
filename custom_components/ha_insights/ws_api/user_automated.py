"""WS handler for manually marking an insight as already automated
(#114 follow-up).

The conflict scanner can't see every way a pattern gets automated
(Node-RED, AppDaemon, device-side logic, automations it can't match).
This lets the user say "this one is covered". The mark is stored per
(detector, pattern, entity), so it survives re-scans and cohort
changes, and the scan pipeline re-applies it as a "Marked by you"
chip on the "already automated" pill. Same permission level as
dismiss/retire.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components import websocket_api

from ._helpers import _get_store

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


@websocket_api.websocket_command(
    {
        vol.Required("type"): "home_insights/set_user_automated",
        vol.Required("insight_id"): str,
        vol.Required("automated"): bool,
    }
)
@websocket_api.async_response
async def ws_set_user_automated(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Mark or unmark an insight as already automated."""
    store = _get_store(hass)
    if store is None:
        connection.send_error(msg["id"], "not_set_up", "Store not initialized")
        return
    ok = await store.set_user_automated(msg["insight_id"], msg["automated"])
    if not ok:
        connection.send_error(
            msg["id"],
            "not_found",
            f"No insight {msg['insight_id']!r}, or it has no entities to mark",
        )
        return
    connection.send_result(msg["id"])


__all__ = ["ws_set_user_automated"]
