"""lib/device_compat: device registry access on old and new HA.

New HA (2026.12+) logs deprecation warnings, breaking in 2027.9/2027.10,
for: ``device_registry.devices`` used as a mapping, DeviceEntry-only
attributes read on a ``ChildDeviceEntry``, and ``DeviceEntry.config_entries``.
These fakes mimic both shapes; the "new" ones raise where HA would warn,
so a test fails if the helper touches a deprecated path.
"""
from __future__ import annotations

from collections import UserDict
from types import SimpleNamespace

import pytest

from custom_components.ha_insights.lib.device_compat import (
    device_attr,
    device_config_entry_ids,
    device_connections,
    iter_devices,
)


class _Deprecated(AssertionError):
    pass


# ---------- old HA shapes ---------------------------------------------


class OldDeviceEntry:
    __slots__ = ("config_entries", "connections", "id", "manufacturer")

    def __init__(self, dev_id: str) -> None:
        self.id = dev_id
        self.manufacturer = "Acme"
        self.connections = {("mac", "aa:bb")}
        self.config_entries = {"entry1", "entry2"}


class OldItems(UserDict):
    pass


# ---------- new HA shapes ---------------------------------------------


class NewDeviceEntry:
    __slots__ = ("config_entry_id", "connections", "id", "manufacturer")

    def __init__(self, dev_id: str) -> None:
        self.id = dev_id
        self.manufacturer = "Acme"
        self.connections = {("mac", "aa:bb")}
        self.config_entry_id = "entry1"

    @property
    def config_entries(self) -> set[str]:
        raise _Deprecated("config_entries is deprecated")


class ChildDeviceEntry:
    __slots__ = ("config_entry_id", "id")

    def __init__(self, dev_id: str) -> None:
        self.id = dev_id
        self.config_entry_id = "entry1"

    def __getattr__(self, name: str):
        raise _Deprecated(f"ChildDeviceEntry.{name}")


class NewDevicesView:
    def __init__(self, entries: dict) -> None:
        self._entries = entries

    def __iter__(self):
        return iter(self._entries.values())

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        raise _Deprecated(f"devices.{name}")


# ---------- tests ------------------------------------------------------


def test_iter_devices_old_ha() -> None:
    reg = SimpleNamespace(devices=OldItems({"a": OldDeviceEntry("a")}))
    assert [d.id for d in iter_devices(reg)] == ["a"]


def test_iter_devices_new_ha_never_uses_the_mapping() -> None:
    reg = SimpleNamespace(devices=NewDevicesView({"a": NewDeviceEntry("a")}))
    assert [d.id for d in iter_devices(reg)] == ["a"]


@pytest.mark.parametrize("dev", [OldDeviceEntry("a"), NewDeviceEntry("a")])
def test_main_device_attrs(dev) -> None:
    assert device_attr(dev, "manufacturer") == "Acme"
    assert device_connections(dev) == {("mac", "aa:bb")}


def test_child_device_gets_defaults_without_touching_the_shim() -> None:
    child = ChildDeviceEntry("c")
    assert device_attr(child, "manufacturer") is None
    assert device_attr(child, "via_device_id", "x") == "x"
    assert device_connections(child) == set()
    assert device_attr(None, "model") is None


def test_config_entry_ids_old_and_new() -> None:
    assert device_config_entry_ids(OldDeviceEntry("a")) == {"entry1", "entry2"}
    assert device_config_entry_ids(NewDeviceEntry("a")) == {"entry1"}
    assert device_config_entry_ids(ChildDeviceEntry("c")) == {"entry1"}
    assert device_config_entry_ids(None) == set()
