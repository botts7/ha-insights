"""Mobile push skips a notify service that doesn't exist (yet).

Right after a restart the mobile_app integration may still be loading,
so notify.mobile_app_<phone> isn't registered. That used to log an
ERROR with a ServiceNotFound traceback per insight.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.ha_insights.notifications import mobile as mod


class _Services:
    def __init__(self, available: set[str]) -> None:
        self.available = available
        self.calls: list[str] = []

    def has_service(self, domain: str, service: str) -> bool:
        return domain == "notify" and service in self.available

    async def async_call(self, domain, service, data, blocking=False) -> None:
        if service not in self.available:
            raise AssertionError("called a missing service")
        self.calls.append(service)


@pytest.mark.asyncio
async def test_missing_notify_service_is_skipped(monkeypatch, caplog) -> None:
    services = _Services({"mobile_app_tablet"})
    hass = SimpleNamespace(services=services)
    insight = SimpleNamespace(
        id="abc", confidence=0.9, target_user_id=None, target_user_id_confidence=None,
    )
    monkeypatch.setattr(mod, "_build_payload", lambda _i: {"message": "x"})
    monkeypatch.setattr(
        "custom_components.ha_insights.notifications.user_routing.resolve_notify_targets",
        lambda _h, targets, target_user_id=None: list(targets),
    )
    await mod.fire_mobile_notifications(
        hass,
        insight,
        notify_services=["notify.mobile_app_phone", "notify.mobile_app_tablet"],
        policy={},
        entry_id="test-missing-service",
    )
    assert services.calls == ["mobile_app_tablet"]
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
