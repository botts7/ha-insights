"""Devices that are offline on purpose: "I unplugged it, stop telling me".

Follow-up to issue #116. A user unplugs an ESP32 for a while but keeps
it in HA because it's coming back. Every one of its entities goes
`unavailable` and the offline-type detectors each flag it, which is
dozens of insights about something the user did deliberately. Retiring
them is wrong (the user DOES want alerts once it's back), and "managed
externally" hides the device for good.

This flag is temporary by design:

- While a device is flagged, insights from the offline-type detectors
  that reference it are dropped. Every other detector still runs.
- The flag clears itself once the device is back online, so normal
  monitoring resumes without the user having to remember.

"Back online" uses a majority rule over the device's entities that
have a definite state: more available than `unavailable`. `unknown`
counts as neither. This copes with merged devices (an ESPHome device
that also carries a router `device_tracker`, see v1.24.1): one live
tracker can't outvote a dozen dark ESPHome entities. It also copes
with one long-broken sensor on a device that's otherwise back.

Zero HA imports. Pure functions over plain values.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .managed_externally import filter_insights

# Detectors whose whole job is "this thing is offline / flapping".
OFFLINE_DETECTORS: frozenset[str] = frozenset(
    {
        "unavailable_device_fixit",
        "critical_device_offline",
        "orphan_device",
        "reboot_loop",
    }
)

_UNAVAILABLE = "unavailable"
_INDETERMINATE: frozenset[str] = frozenset({"unknown", ""})


def is_back_online(states: Iterable[str | None]) -> bool:
    """True when more of the device's entities are available than not.

    `states` is the current state string of each enabled entity on the
    device (None for entities with no state object, which are ignored).
    A device with no definite states is NOT back online.
    """
    available = 0
    unavailable = 0
    for state in states:
        if state is None or state in _INDETERMINATE:
            continue
        if state == _UNAVAILABLE:
            unavailable += 1
        else:
            available += 1
    return available > unavailable


def devices_back_online(
    flagged: Iterable[str],
    states_by_device: Mapping[str, Iterable[str | None]],
) -> set[str]:
    """Flagged devices that have come back and should be un-flagged.
    Devices missing from `states_by_device` (deleted from HA) stay put
    so the user can see and clear them."""
    return {
        device_id
        for device_id in flagged
        if device_id in states_by_device
        and is_back_online(states_by_device[device_id])
    }


def filter_offline_insights(
    insights: Iterable[Any],
    flagged: frozenset[str],
    device_of: Mapping[str, str | None],
) -> tuple[list[Any], list[Any]]:
    """Split into (kept, suppressed). Only insights from OFFLINE_DETECTORS
    that reference a flagged device are suppressed."""
    insights = list(insights)
    if not flagged:
        return insights, []
    offline = [i for i in insights if getattr(i, "detector", "") in OFFLINE_DETECTORS]
    if not offline:
        return insights, []
    _kept_offline, suppressed = filter_insights(offline, flagged, dict(device_of))
    suppressed_ids = {id(i) for i in suppressed}
    kept = [i for i in insights if id(i) not in suppressed_ids]
    return kept, suppressed


__all__ = [
    "OFFLINE_DETECTORS",
    "devices_back_online",
    "filter_offline_insights",
    "is_back_online",
]
