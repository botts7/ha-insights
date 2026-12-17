"""Device registry access that works before and after HA's 2026.12 rework.

Newer HA (warnings now, breaking in 2027.9 / 2027.10):

- ``device_registry.devices`` is no longer a mapping. Iterating it yields
  the device entries; ``.values()`` / ``[id]`` / ``.get()`` log a
  deprecation warning. On older HA it is a dict keyed by device id, so
  iterating it yields ids. ``iter_devices`` handles both.
- ``async_get(device_id)`` can return a ``ChildDeviceEntry``, which has no
  ``connections``, ``manufacturer``, ``model``, ``via_device_id`` and the
  like. Reading them logs a warning and returns a default.
  ``device_attr`` / ``device_connections`` return the default without
  touching the shim.
- ``DeviceEntry.config_entries`` is replaced by ``config_entry_id`` (a
  device belongs to one config entry). ``device_config_entry_ids`` reads
  whichever exists.

Attribute checks go through the class (``hasattr(type(dev), name)``):
attrs slots and properties live there, while the child-device shim is an
instance ``__getattr__`` that would log the warning.
"""
from __future__ import annotations

from typing import Any


def iter_devices(dev_reg: Any) -> list[Any]:
    """Every (main) device entry in the registry, on any HA version."""
    devices = dev_reg.devices
    # Old HA: a dict subclass (values() defined on the class). New HA: a
    # view whose mapping methods only exist via a warning __getattr__.
    if hasattr(type(devices), "values"):
        return list(devices.values())
    return list(devices)


def device_attr(dev: Any, name: str, default: Any = None) -> Any:
    """``dev.<name>``, or ``default`` when this kind of entry lacks it
    (a child device's manufacturer, model, via_device_id, ...)."""
    if dev is None or not hasattr(type(dev), name):
        return default
    value = getattr(dev, name)
    return default if value is None else value


def device_connections(dev: Any) -> set[tuple[str, str]]:
    """The device's connections; empty for child devices."""
    return set(device_attr(dev, "connections", set()) or set())


def device_config_entry_ids(dev: Any) -> set[str]:
    """Config entry ids the device belongs to, on any HA version."""
    if dev is None:
        return set()
    if hasattr(type(dev), "config_entry_id"):
        entry_id = dev.config_entry_id
        return {entry_id} if isinstance(entry_id, str) else set()
    return {e for e in (getattr(dev, "config_entries", None) or ()) if isinstance(e, str)}
