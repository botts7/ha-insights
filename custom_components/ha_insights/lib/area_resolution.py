"""Effective area of an entity, matching what the HA UI shows.

An entity registry entry's own `area_id` is only an OVERRIDE. When it
is None the entity inherits its device's area, and HA's UI (entity
settings, search, area pages) shows that inherited area. Reading only
`entity_entry.area_id` treats every inheriting entity as unassigned,
which made location detectors propose areas users had already set on
the device (issue #116).

Zero HA imports. Pure function over plain values.
"""
from __future__ import annotations

from collections.abc import Mapping


def effective_area_id(
    entity_area_id: str | None,
    device_id: str | None,
    device_area: Mapping[str, str | None],
) -> str | None:
    """Entity's own area, else its device's area, else None."""
    if entity_area_id:
        return entity_area_id
    if device_id:
        return device_area.get(device_id) or None
    return None
