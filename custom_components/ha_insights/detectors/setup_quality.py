"""SetupQualityDetector — what data the user has, what they could add.

Most of the detectors in this integration produce quality output that
scales with the user's HA setup completeness. A user with no Mobile
App + few area assignments gets useless results from PhoneActivity,
PresenceInference, and the goal tracker. The same detectors light up
brilliantly once those integrations are in place.

This detector inspects the user's HA setup and reports per-detector
quality tiers + the concrete next step that would unlock the next
tier. Output is one PATTERN_OBSERVATION per detector category, plus
one summary insight rolling up the overall setup health.

Quality tiers (per detector):
  - USELESS — required data sources don't exist, detector can't fire
  - LIMITED — minimum data exists, results will be sparse / shallow
  - GOOD    — typical setup, results are reliable
  - GREAT   — ideal setup, every signal the detector can use is wired

Each detector listed below has a `requirements` dict mapping tier
to a list of human-readable data-source descriptions. The checker
evaluates each in order and surfaces the highest tier reached + the
next-tier gap as actionable advice.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ..insight import Insight, InsightKind
from ..lib.area_resolution import effective_area_id
from ..lib.device_compat import iter_devices
from .base import Detector, DetectorContext, register_detector


def _device_area_map(hass: Any) -> dict[str, str | None]:
    """device_id -> area_id, so entities that inherit their device's
    area count as placed (same fix as #116 for location proposals)."""
    try:
        from homeassistant.helpers import device_registry as dr

        return {d.id: d.area_id for d in iter_devices(dr.async_get(hass))}
    except Exception:
        return {}


def _entity_area(entry: Any, device_area: dict[str, str | None]) -> str | None:
    return effective_area_id(entry.area_id, entry.device_id, device_area)

if TYPE_CHECKING:
    pass


# Data-source predicates. Each is a function taking ctx and returning
# (bool present, str detail) so the advice text can include specifics
# (e.g., "found 12 areas" not just "areas exist").

def _has_mobile_app_gps(ctx: DetectorContext) -> tuple[bool, str]:
    n = 0
    for s in ctx.hass.states.async_all():
        if s.entity_id.startswith("device_tracker.") and (
            (s.attributes or {}).get("source_type") == "gps"
        ):
            n += 1
    return (n > 0, f"{n} GPS device_tracker(s)")


def _has_charging_sensor(ctx: DetectorContext) -> tuple[bool, str]:
    n = 0
    for s in ctx.hass.states.async_all():
        eid = s.entity_id
        if (
            eid.startswith("binary_sensor.") and eid.endswith("_charging")
        ) or (
            eid.startswith("sensor.") and eid.endswith("_battery_state")
        ):
            n += 1
    return (n > 0, f"{n} phone-charging sensor(s)")


def _has_activity_sensor(ctx: DetectorContext) -> tuple[bool, str]:
    n = 0
    for s in ctx.hass.states.async_all():
        if s.entity_id.startswith("sensor.") and s.entity_id.endswith(
            "_activity"
        ):
            n += 1
    return (n > 0, f"{n} phone activity sensor(s)")


def _has_area_coverage(ctx: DetectorContext) -> tuple[bool, str]:
    """≥ 50% of entities (non-system) have areas assigned."""
    total = 0
    with_area = 0
    try:
        from homeassistant.helpers import (
            area_registry as ar,
        )
        from homeassistant.helpers import (
            entity_registry as er,
        )

        reg = er.async_get(ctx.hass)
        device_area = _device_area_map(ctx.hass)
        for entry in reg.entities.values():
            if entry.disabled_by or entry.hidden_by:
                continue
            total += 1
            if _entity_area(entry, device_area):
                with_area += 1
        area_reg = ar.async_get(ctx.hass)
        n_areas = len(list(area_reg.async_list_areas()))
    except Exception:
        return (False, "registry not available")
    if total == 0:
        return (False, "no entities")
    pct = with_area / total
    return (
        pct >= 0.5,
        f"{with_area}/{total} entities ({pct*100:.0f}%) tagged, "
        f"{n_areas} areas",
    )


def _has_many_areas(ctx: DetectorContext, threshold: int = 5) -> tuple[bool, str]:
    try:
        from homeassistant.helpers import area_registry as ar

        n = len(list(ar.async_get(ctx.hass).async_list_areas()))
    except Exception:
        return (False, "registry not available")
    return (n >= threshold, f"{n} areas defined")


def _has_recorder_retention(
    ctx: DetectorContext, min_days: int = 30
) -> tuple[bool, str]:
    try:
        from homeassistant.components.recorder import get_instance

        rec = get_instance(ctx.hass)
        keep = getattr(rec, "keep_days", None) or getattr(
            rec, "_keep_days", None
        )
    except Exception:
        return (False, "recorder not loaded")
    if keep is None:
        return (False, "keep_days unset")
    return (keep >= min_days, f"recorder.keep_days = {keep}")


def _has_goals_configured(ctx: DetectorContext) -> tuple[bool, str]:
    try:
        from ..const import DOMAIN

        for entry in ctx.hass.config_entries.async_entries(DOMAIN):
            raw = entry.options.get("goals_json") or entry.data.get(
                "goals_json"
            )
            if raw:
                import json

                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict) and parsed:
                        return (True, f"{len(parsed)} goal(s) set")
                except json.JSONDecodeError:
                    return (False, "goals_json present but malformed")
    except Exception:
        pass
    return (False, "no goals set")


_LOCAL_INTEGRATION_PLATFORMS: frozenset[str] = frozenset({
    "esphome", "mqtt", "zha", "zwave_js", "matter", "knx", "modbus",
    "shelly", "tasmota", "wled", "deconz", "zigbee2mqtt", "rfxtrx",
    "rflink", "homekit_controller", "lutron_caseta", "hue", "axis",
    "amcrest", "frigate", "blueiris", "reolink",
})
# v1.5.19: only domains the user ACTIVELY CONTROLS count toward the
# manual-event check. Sensor / binary_sensor / device_tracker readings
# come from local integrations with no context (the device reports
# autonomously), but they're telemetry — not user signals. Without
# this domain filter, every Zigbee temperature sensor reading was
# inflating the "physical events" count. Mirrors ManualHabitDetector's
# _DOMAIN_SERVICE_MAP plus `event` for button-platform entities.
_INTERACTIVE_DOMAINS: frozenset[str] = frozenset({
    "light", "switch", "fan", "input_boolean", "lock", "cover",
    "climate", "media_player", "vacuum", "button", "event",
    "scene", "script", "select", "number", "input_select",
    "input_number", "input_button",
})


# v1.12.5 — Hardware + history coverage predicates for the new
# detectors added since v1.6+. Each answers a yes/no with a detail
# string the recipe surfaces in advice.


def _device_class_areas(
    ctx: DetectorContext,
    device_classes: frozenset[str],
) -> tuple[int, int]:
    """Return (n_areas_with_class, n_areas_total).

    Counts an area as "has class" when at least one entity in that
    area has `attributes.device_class ∈ device_classes`. Used by the
    motion/temp/contact coverage predicates.
    """
    try:
        from homeassistant.helpers import area_registry as ar
        from homeassistant.helpers import entity_registry as er
    except ImportError:
        return (0, 0)
    e_reg = er.async_get(ctx.hass)
    a_reg = ar.async_get(ctx.hass)
    areas_with = set()
    # v1.14.11: HA renamed `AreaEntry.area_id` → `AreaEntry.id`.
    # Tolerate both via getattr so we don't break on either side
    # of the rename.
    all_areas = {
        getattr(a, "id", None) or getattr(a, "area_id", None)
        for a in a_reg.async_list_areas()
    }
    all_areas.discard(None)
    device_area = _device_area_map(ctx.hass)
    for ent in e_reg.entities.values():
        if ent.disabled_by or ent.hidden_by:
            continue
        area_id = _entity_area(ent, device_area)
        if not area_id:
            continue
        state = ctx.hass.states.get(ent.entity_id)
        if state is None:
            continue
        dc = state.attributes.get("device_class")
        if isinstance(dc, str) and dc.lower() in device_classes:
            areas_with.add(area_id)
    return (len(areas_with), len(all_areas))


_MOTION_CLASSES: frozenset[str] = frozenset(
    {"motion", "occupancy", "presence"}
)
_TEMP_CLASSES: frozenset[str] = frozenset({"temperature"})
_CONTACT_CLASSES: frozenset[str] = frozenset(
    {"door", "window", "opening", "garage_door"}
)
_LUX_CLASSES: frozenset[str] = frozenset({"illuminance"})


def _has_motion_coverage(ctx: DetectorContext) -> tuple[bool, str]:
    """≥ 1/3 of areas have at least one motion-class sensor."""
    have, total = _device_class_areas(ctx, _MOTION_CLASSES)
    if total == 0:
        return (False, "no areas defined")
    return (have * 3 >= total, f"{have}/{total} areas with motion sensor")


def _has_temp_coverage(ctx: DetectorContext) -> tuple[bool, str]:
    """≥ 1/2 of areas have at least one temperature sensor."""
    have, total = _device_class_areas(ctx, _TEMP_CLASSES)
    if total == 0:
        return (False, "no areas defined")
    return (have * 2 >= total, f"{have}/{total} areas with temp sensor")


def _has_multi_temp_per_class(ctx: DetectorContext) -> tuple[bool, str]:
    """Location-proposal + physical-device-link need ≥ 2 tagged
    siblings per device_class. Check at least one class meets that."""
    try:
        from homeassistant.helpers import entity_registry as er
    except ImportError:
        return (False, "registry not available")
    e_reg = er.async_get(ctx.hass)
    device_area = _device_area_map(ctx.hass)
    by_class: dict[str, set[str]] = {}
    for ent in e_reg.entities.values():
        if ent.disabled_by or ent.hidden_by:
            continue
        area_id = _entity_area(ent, device_area)
        if not area_id:
            continue
        state = ctx.hass.states.get(ent.entity_id)
        if state is None:
            continue
        dc = state.attributes.get("device_class")
        if isinstance(dc, str):
            by_class.setdefault(dc.lower(), set()).add(area_id)
    qualifying = [c for c, areas in by_class.items() if len(areas) >= 2]
    return (
        len(qualifying) > 0,
        f"{len(qualifying)} device_class(es) with ≥2 tagged entities "
        f"({', '.join(qualifying[:3])}{'…' if len(qualifying) > 3 else ''})",
    )


def _has_event_entities(ctx: DetectorContext) -> tuple[bool, str]:
    """ButtonPressHabitDetector needs `event.*` entities (HA native
    button platform). Most Zigbee/Z-Wave button vendors expose these
    via ZHA / Z-Wave JS / deconz / zigbee2mqtt."""
    n = 0
    for s in ctx.hass.states.async_all():
        if s.entity_id.startswith("event."):
            n += 1
    return (n > 0, f"{n} event.* entities (smart buttons)")


def _has_weather_integration(ctx: DetectorContext) -> tuple[bool, str]:
    """WeatherCorrelationDetector needs at least one weather entity."""
    n = 0
    for s in ctx.hass.states.async_all():
        if s.entity_id.startswith("weather."):
            n += 1
    return (n > 0, f"{n} weather.* entities")


def _has_active_automations(ctx: DetectorContext) -> tuple[bool, str]:
    """AutomationAuditDetector needs existing automations to audit."""
    n = 0
    for s in ctx.hass.states.async_all():
        if s.entity_id.startswith("automation."):
            n += 1
    return (n > 0, f"{n} automations defined")


def _has_recorder_7d(ctx: DetectorContext) -> tuple[bool, str]:
    """Frequency anomaly + state shift need ≥ 7 days of history."""
    return _has_recorder_retention(ctx, min_days=7)


def _has_recorder_14d(ctx: DetectorContext) -> tuple[bool, str]:
    """Seasonality detection needs ≥ 14 days for the weekly pattern."""
    return _has_recorder_retention(ctx, min_days=14)


def _has_user_context_events(ctx: DetectorContext) -> tuple[bool, str]:
    """Buffer must contain at least some events that look manual.
    "Manual" = either (a) HA dashboard/app click (context_user_id set)
    or (b) physical switch press (no user_id AND no parent_id AND
    entity from a local integration AND entity is in a domain the user
    actively controls).

    v1.5.19 bugfix: the v1.5.18 version counted ANY event with no
    context from a local integration as "physical" — which over-counted
    passive sensor telemetry (Zigbee temp readings, ESPHome humidity
    polls, etc.) as button presses. Now restricted to interactive
    domains only."""
    if ctx.event_buffer is None:
        return (False, "buffer empty")
    # Local-integration entity set for the physical-switch heuristic.
    local_entities: set[str] = set()
    if ctx.hierarchy is not None:
        for eid, platform in ctx.hierarchy.integration_of.items():
            if platform in _LOCAL_INTEGRATION_PLATFORMS:
                local_entities.add(eid)
    n_manual = 0  # HA UI / app
    n_physical = 0  # likely physical switch (no context + local + interactive)
    n_total = 0
    for ev in ctx.event_buffer.query():
        n_total += 1
        if ev.context_user_id is not None:
            n_manual += 1
        elif (
            getattr(ev, "context_parent_id", None) is None
            and ev.entity_id in local_entities
            and ev.domain in _INTERACTIVE_DOMAINS
        ):
            n_physical += 1
    if n_total == 0:
        return (False, "buffer empty")
    combined = n_manual + n_physical
    pct = combined / n_total * 100
    detail = (
        f"{combined}/{n_total} manual events ({pct:.0f}%) — "
        f"{n_manual} UI + {n_physical} likely physical"
    )
    return (combined >= 20, detail)


# Per-feature setup recipes. Order matters — checks evaluate top→bottom;
# first MET tier wins (with "great" requiring all earlier tiers' deps
# implicitly through cascade).

_RECIPES: list[dict[str, Any]] = [
    {
        "name": "Sleep & commute (PhoneActivityDetector)",
        "feature_key": "phone_activity",
        # One-line action the user can act on without opening the
        # insight payload. Surfaced in the insight title.
        "next_step": "install the Home Assistant Companion App on your phone",
        # Deep-link the user lands on when they click the "Set this
        # up" / "Manage" button on the setup-guide card. Two flavours:
        #   - internal HA path → opens in same tab via <a href>
        #   - external URL     → external_url=True opens in new tab
        # Use `None` for features whose remedy is behavioural (no URL
        # is meaningful — e.g. "use HA for a week").
        #
        # **v1.12.10 fix**: was pointing to
        # companion.home-assistant.io marketing site, only useful
        # for a user who DOESN'T have the app yet. At GOOD/GREAT
        # tier the user already has it and the button became dead
        # weight. The mobile_app integration page works for both
        # cases:
        #   - User without app → opens HA integrations dashboard
        #     to add it
        #   - User with app    → opens existing mobile_app
        #     integration's device list to manage / re-pair
        "setup_url": "/config/integrations/integration/mobile_app",
        "setup_url_label": "Manage mobile devices",
        "setup_url_external": False,
        # Concrete scenarios this feature would unlock at GOOD tier.
        # The user sees these in the insight explanation so they
        # know WHY it's worth fixing.
        "scenarios": [
            "Detect your typical sleep window from phone charge times",
            "Flag when you leave home and arrive home most days",
            "Suggest a charge reminder if you'd run flat before bedtime",
            "Trigger morning routines when you usually wake (after 7 days of data)",
        ],
        "tiers": [
            (
                "USELESS",
                [_has_mobile_app_gps],
                "No GPS-source device_tracker found. Install HA Companion App "
                "on your phone to unlock sleep + commute insights.",
            ),
            (
                "LIMITED",
                [_has_mobile_app_gps],
                "Mobile App GPS tracker detected — commute pattern "
                "(depart/return) can fire. For sleep window, also enable the "
                "'Charging' sensor in the app's Manage Sensors screen.",
            ),
            (
                "GOOD",
                [_has_mobile_app_gps, _has_charging_sensor],
                "Both device tracker AND charging sensor present — sleep "
                "window + commute can be derived.",
            ),
            (
                "GREAT",
                [_has_mobile_app_gps, _has_charging_sensor, _has_activity_sensor],
                "All three signals (location + charging + activity) wired — "
                "full circadian rhythm + commute reliability available.",
            ),
        ],
    },
    {
        "name": "Room presence inference",
        "feature_key": "presence_inference",
        # NOTE: /config/areas/dashboard only LISTS areas — there's
        # no entity-assignment workflow from that page. The correct
        # path is /config/devices: setting an Area on a device
        # cascades to every entity that device owns, so a few
        # clicks covers dozens of entities. Per-entity assignment
        # exists at /config/entities but is slower.
        "next_step": (
            "set an Area on each device under Settings → Devices & Services → "
            "Devices (it cascades to all that device's entities)"
        ),
        "setup_url": "/config/devices/dashboard",
        "setup_url_label": "Assign devices to areas",
        "setup_url_external": False,
        "scenarios": [
            "Detect 'you're usually in the kitchen at 07:15 on weekdays'",
            "Flag rooms that haven't been used in the lookback window",
            "Suggest area-scoped automations (kitchen presence → kitchen lights)",
            "Power room-by-room energy and activity dashboards",
        ],
        "tiers": [
            (
                "USELESS",
                [_has_area_coverage],
                "Most entities aren't tagged with an Area. Open Settings → "
                "Devices & Services → Devices and set an Area on each device "
                "— every entity that device owns inherits it, so this is the "
                "fastest path. Per-entity overrides live under Settings → "
                "Entities. Without area tags the detector can't infer where "
                "the user is.",
            ),
            (
                "LIMITED",
                [_has_area_coverage],
                "Some areas covered — presence inference will fire but only "
                "for tagged rooms. Tag the rest for full-house coverage.",
            ),
            (
                "GOOD",
                [_has_area_coverage, _has_many_areas],
                "Healthy area + entity coverage — presence inference will "
                "produce reliable room-level insights.",
            ),
            (
                "GREAT",
                [_has_area_coverage, _has_many_areas, _has_recorder_retention],
                "Area coverage + 30d+ recorder = stable seasonal-pattern "
                "detection at room granularity.",
            ),
        ],
    },
    {
        "name": "Manual habits & routines",
        "feature_key": "manual_habit",
        # v1.5.18: physical switches count too now (no user_id + no
        # parent_id + local integration = likely wall-switch press).
        # Update the user-facing text to reflect that.
        "next_step": (
            "use your home for a week — press wall switches, tap dashboard, "
            "use the mobile app; anything user-initiated rather than "
            "scheduled gets recorded as a manual habit"
        ),
        # **v1.12.10 fix**: previously None because the remedy is
        # behavioural ("just use HA for a week"). User reported the
        # Manage button felt missing — without a link, the user has
        # nowhere to GO to watch this feature work. Link to the HA
        # Insights panel itself so they can watch manual_habit
        # insights surface as they accumulate.
        "setup_url": "/ha-insights",
        "setup_url_label": "View HA Insights panel",
        "setup_url_external": False,
        "scenarios": [
            "Spot 'you toggle the lounge lamp manually at 18:42 on weeknights'",
            "Bundle related actions into a multi-entity 'evening routine'",
            "Suggest automating the manual steps you keep doing yourself",
            "Distinguish your habits from automation noise in the timeline",
        ],
        "tiers": [
            (
                "USELESS",
                [_has_user_context_events],
                "No recent manual events detected in the 14-day buffer. "
                "Manual events are HA UI clicks, mobile-app toggles, AND "
                "physical switch presses (when the entity is from a local "
                "integration like Zigbee, Z-Wave, ESPHome, MQTT, or Hue's "
                "local bridge). Either you automate everything (great "
                "problem to have), or HA hasn't seen enough activity yet.",
            ),
            (
                "LIMITED",
                [_has_user_context_events],
                "Some manual events present — ManualHabit and Routine "
                "detectors will fire on the clearest patterns.",
            ),
            (
                "GOOD",
                [_has_user_context_events, _has_area_coverage],
                "Manual events + area tagging — both detectors will surface "
                "high-quality suggestions with room context.",
            ),
            (
                "GREAT",
                [_has_user_context_events, _has_area_coverage, _has_recorder_retention],
                "All signals + 30d recorder retention — pattern detection "
                "benefits from longer history.",
            ),
        ],
    },
    {
        "name": "Goal tracking",
        "feature_key": "goal_tracker",
        "next_step": "set bedtime / wake / commute targets in Configure → Advanced",
        # v1.5.30: link directly at the HA Insights tile rather than
        # the integrations dashboard. v1.5.17 had backed off to the
        # dashboard after the per-integration URL was reportedly blank
        # on some HA builds; that issue hasn't reproduced on HA 2023.1+
        # (HACS's effective minimum), and the dashboard hop is now
        # the bigger UX cost — users land on a sea of tiles instead of
        # the one tile that has the Configure button they want. If a
        # future HA regresses, restore /config/integrations as a
        # fallback in a hotfix; version-gating per-build for one URL
        # would cost more than it saves.
        "setup_url": "/config/integrations/integration/ha_insights",
        "setup_url_label": "Open HA Insights → Configure → Advanced",
        "setup_url_external": False,
        "scenarios": [
            "Track 'you make it to bedtime by 22:30 on 4 of 7 nights'",
            "Score how often you leave for work on time",
            "Tell you when a goal is trending up (or slipping)",
            "Trigger a nudge automation when you're at risk of missing a goal",
        ],
        "tiers": [
            (
                "USELESS",
                [_has_goals_configured],
                "No goals defined. Add JSON to Settings → HA Insights → "
                "Configure → goals_json. Example: "
                "`{\"bedtime_by\": \"22:30\", \"home_by\": \"18:30\"}`.",
            ),
            (
                "LIMITED",
                [_has_goals_configured],
                "Goals configured — adherence tracking will fire.",
            ),
            (
                "GOOD",
                [_has_goals_configured, _has_mobile_app_gps],
                "Goals + phone data — accurate hit/miss tracking against "
                "observed behavior.",
            ),
            (
                "GREAT",
                [_has_goals_configured, _has_mobile_app_gps, _has_charging_sensor],
                "Every goal type (commute + sleep) has the data source it needs.",
            ),
        ],
    },
    # v1.12.5 — Recipes for the v1.6+ research-backed detectors
    # that weren't covered by the original four. Each focuses on
    # the data dependency that actually limits the detector, not
    # on per-detector duplication.
    {
        "name": "Research-backed pattern detection",
        "feature_key": "research_pattern",
        # v1.12.7: the user actually has TWO knobs to turn here,
        # because the detectors split on data source.
        #
        #   - StateShift + LaggedCorrelation read the HA Insights
        #     14-day rolling EVENT BUFFER (no recorder needed).
        #     Those fire automatically once enough events accumulate.
        #   - FrequencyAnomaly + Seasonality read the RECORDER for
        #     their long-term baselines. Those need `purge_keep_days`
        #     bumped if HA's default is < 14d.
        #
        # The "next_step" was previously "increase recorder
        # retention" — misleading for half the detectors it claimed
        # to cover. Reworded to say "let the integration accumulate
        # events" (passive — happens automatically over 7-14 days
        # of normal HA use) and link to recorder docs only for the
        # subset that actually depends on it.
        "next_step": (
            "let the event buffer fill (just keep using HA for ~7-14 "
            "days). For frequency anomaly + seasonality specifically, "
            "bump recorder.purge_keep_days if it's below 14d."
        ),
        "setup_url": "https://www.home-assistant.io/integrations/recorder/#purge_keep_days",
        "setup_url_label": "Recorder docs (only needed for some detectors)",
        "setup_url_external": True,
        "scenarios": [
            "FrequencyAnomalyDetector (v0.9, uses recorder) flags "
            "entities firing unusually often/rarely vs their own "
            "7-day baseline",
            "StateShiftDetector (v1.8.2, uses event buffer) flags "
            "'your routine shifted on YYYY-MM-DD' so other detectors "
            "don't treat the new pattern as anomalous",
            "SeasonalityDetector (v0.9, uses recorder) catches weekly "
            "cycles (weekday vs weekend) — needs the longer window",
            "LaggedCorrelationDetector (v0.9 + v1.9.1, uses event "
            "buffer) — transfer-entropy direction check on observed "
            "pair lags",
        ],
        "tiers": [
            (
                "USELESS",
                [_has_recorder_7d],
                "Recorder retention is below 7 days AND the event "
                "buffer hasn't filled yet. FrequencyAnomaly + "
                "Seasonality need recorder retention; StateShift + "
                "LaggedCorrelation just need time for the integration's "
                "own 14-day event buffer to accumulate. Bump "
                "`recorder.purge_keep_days` AND give it a week.",
            ),
            (
                "LIMITED",
                [_has_recorder_7d],
                "7+ days of recorder history — FrequencyAnomaly fires; "
                "event-buffer-driven detectors (StateShift, "
                "LaggedCorrelation) fire once they have enough events.",
            ),
            (
                "GOOD",
                [_has_recorder_14d],
                "14+ days of recorder — Seasonality detection (weekly "
                "cycle) becomes reliable. Event-buffer detectors "
                "already at full lookback by this point.",
            ),
            (
                "GREAT",
                [_has_recorder_14d, _has_user_context_events],
                "14+ days of history AND interactive event data — "
                "every research-backed detector has enough signal to "
                "calibrate properly.",
            ),
        ],
    },
    {
        "name": "Cross-integration dedup + room inference",
        "feature_key": "cross_integration",
        "next_step": (
            "tag at least 2 entities of the same device_class to an Area "
            "(so siblings can be compared)"
        ),
        "setup_url": "/config/devices/dashboard",
        "setup_url_label": "Assign devices to areas",
        "setup_url_external": False,
        "scenarios": [
            "PhysicalDeviceLinkDetector (v1.11.0) — spots entities "
            "from different integrations that are actually the same "
            "physical device (Tuya Cloud + BLE; Govee Cloud + BLE; "
            "Hue Bridge + Matter)",
            "LocationProposalDetector (v1.11.5) — suggests an area "
            "for unassigned sensors based on correlation with "
            "already-tagged siblings",
            "🔗 dedup pill in bulk-area-assign dialog",
            "🆔 + 👆 + 📡 Find My Device buttons surface the right "
            "action for each entity (v1.10–v1.12)",
        ],
        "tiers": [
            (
                "USELESS",
                [_has_multi_temp_per_class],
                "No device_class has ≥ 2 tagged sibling entities. "
                "Both detectors need siblings to compare against — "
                "tag at least 2 temperature (or humidity, illuminance, "
                "etc.) sensors per area for the correlation math to "
                "have anything to work with.",
            ),
            (
                "LIMITED",
                [_has_multi_temp_per_class],
                "Some siblings tagged — Cross-integration dedup + "
                "LocationProposal can fire for those device_classes.",
            ),
            (
                "GOOD",
                [_has_multi_temp_per_class, _has_recorder_7d],
                "Siblings tagged + 7 days of history — Pearson "
                "correlation has enough signal to be reliable.",
            ),
            (
                "GREAT",
                [
                    _has_multi_temp_per_class,
                    _has_recorder_7d,
                    _has_area_coverage,
                ],
                "Sibling tagging + history + broad area coverage — "
                "LocationProposal can rank candidates across many areas "
                "and PhysicalDeviceLink catches cross-integration dupes "
                "across the install.",
            ),
        ],
    },
    {
        "name": "Per-area hardware coverage",
        "feature_key": "hardware_coverage",
        "next_step": (
            "add motion + temperature sensors to areas that lack them — "
            "see Settings → Devices for current coverage"
        ),
        "setup_url": "/config/devices/dashboard",
        "setup_url_label": "Review device coverage",
        "setup_url_external": False,
        "scenarios": [
            "Motion sensors unlock cooccurrence detection + "
            "presence inference + 'lights on with nobody home' "
            "advice",
            "Temperature sensors unlock cross-room comparisons + "
            "HVAC waste detection + LocationProposal accuracy",
            "Smart button entities (event.*) unlock "
            "ButtonPressHabitDetector — many habits become "
            "physically observable",
            "Weather integration unlocks WeatherCorrelationDetector — "
            "'you turn on heating when outdoor temp drops below X'",
            "Existing automations unlock AutomationAuditDetector — "
            "audits each for redundancy, drift, conflicts",
        ],
        "tiers": [
            (
                "USELESS",
                [_has_motion_coverage],
                "Fewer than 1/3 of areas have a motion / occupancy "
                "/ presence sensor. Many of the inference detectors "
                "depend on knowing whether a room is occupied — "
                "without that signal, lights-on-with-nobody-home and "
                "presence-pattern insights can't fire reliably.",
            ),
            (
                "LIMITED",
                [_has_motion_coverage],
                "Some areas have motion sensors — presence detection "
                "fires for those rooms. Adding temp sensors widens the "
                "cross-room comparison surface.",
            ),
            (
                "GOOD",
                [_has_motion_coverage, _has_temp_coverage],
                "Motion + temperature in most areas — the bulk of the "
                "detector library has the signal it needs.",
            ),
            (
                "GREAT",
                [
                    _has_motion_coverage,
                    _has_temp_coverage,
                    _has_event_entities,
                    _has_weather_integration,
                ],
                "Motion + temp + smart buttons + weather — every "
                "currently-shipped detector has its preferred data "
                "source. ButtonPressHabit fires on physical buttons; "
                "WeatherCorrelation links thermostat / blind activity "
                "to outdoor conditions.",
            ),
        ],
    },
    {
        "name": "Automation audit",
        "feature_key": "automation_audit",
        "next_step": (
            "create at least one HA automation — AutomationAuditDetector "
            "audits each for drift, redundancy, conflicts"
        ),
        "setup_url": "/config/automation",
        "setup_url_label": "Open automation editor",
        "setup_url_external": False,
        "scenarios": [
            "AutomationAuditDetector flags 8 finding-classes: drift, "
            "redundant triggers, cross-integration coupling, unused "
            "targets, conflicting schedules, etc.",
            "Deterministic 'fix' YAML for half the findings — no LLM "
            "needed",
            "Optional LLM refinement for the harder cases",
            "Round-robin audit so each automation gets attention over "
            "successive scans (v1.7.2)",
        ],
        "tiers": [
            (
                "USELESS",
                [_has_active_automations],
                "No automations defined yet. AutomationAuditDetector "
                "has nothing to audit. As you create automations, "
                "this section will start firing.",
            ),
            (
                "LIMITED",
                [_has_active_automations],
                "Automations present — audit can fire on each.",
            ),
            (
                "GOOD",
                [_has_active_automations, _has_recorder_7d],
                "Automations + 7d history — drift detection becomes "
                "reliable (comparing intended trigger frequency vs "
                "actual recent firings).",
            ),
            (
                "GREAT",
                [
                    _has_active_automations,
                    _has_recorder_14d,
                    _has_user_context_events,
                ],
                "Automations + 14d history + interactive events — the "
                "audit detector has every signal it can use.",
            ),
        ],
    },
]


@register_detector
class SetupQualityDetector(Detector):
    """Reports data-quality tiers per detector category + summary."""

    name = "setup_quality"
    kind = InsightKind.PATTERN_OBSERVATION
    requires_recorder = False

    async def scan(self, ctx: DetectorContext) -> list[Insight]:
        insights: list[Insight] = []
        per_feature_tiers: list[tuple[str, str]] = []
        # Carry recipe + advice along with the tier so the rollup can
        # surface USELESS gaps inline (the per-feature card path
        # intentionally skips USELESS — see _build_feature_insight).
        # v1.5.33: 4th element = `details` list (per-check detail strings
        # like "1 GPS device_tracker(s)"). Threaded into the summary so
        # setup_steps[i]["signals"] surfaces WHICH signals are wired,
        # not just a count. Lets the GREAT-tier expander show users
        # what's already detected (and re-opens the door to "manage"
        # link instead of hiding it entirely).
        per_feature_full: list[
            tuple[dict[str, Any], str, str, list[str]]
        ] = []
        for recipe in _RECIPES:
            tier, advice, details = self._evaluate_recipe(ctx, recipe)
            per_feature_tiers.append((recipe["name"], tier))
            per_feature_full.append((recipe, tier, advice, details))
            insight = self._build_feature_insight(
                recipe=recipe,
                tier=tier,
                advice=advice,
                details=details,
            )
            if insight is not None:
                insights.append(insight)

        # Roll-up summary — receives full eval so it can list the
        # USELESS gaps inline (since those are no longer their own
        # cards). This is the ONE place a brand-new install will see
        # what's worth setting up.
        summary = self._build_summary_insight(
            per_feature_tiers, per_feature_full
        )
        if summary is not None:
            insights.append(summary)
        return insights

    def _evaluate_recipe(
        self,
        ctx: DetectorContext,
        recipe: dict[str, Any],
    ) -> tuple[str, str, list[str]]:
        """Walk recipe tiers top→bottom, return highest tier whose
        dependencies are ALL met. Also return advice text + per-check
        details."""
        achieved_tier = "USELESS"
        achieved_advice = recipe["tiers"][0][2]
        details: list[str] = []
        for tier_name, checks, advice in recipe["tiers"]:
            tier_met = True
            tier_details: list[str] = []
            for check_fn in checks:
                ok, detail = check_fn(ctx)
                tier_details.append(detail)
                if not ok:
                    tier_met = False
                    break
            if tier_met:
                achieved_tier = tier_name
                achieved_advice = advice
                details = tier_details
        return achieved_tier, achieved_advice, details

    def _build_feature_insight(
        self,
        *,
        recipe: dict[str, Any],
        tier: str,
        advice: str,
        details: list[str],
    ) -> Insight | None:
        # Skip emitting GREAT (no actionable advice) AND USELESS
        # (folded into the rollup so the panel doesn't get spammed
        # with "fix this" cards for features the user hasn't enabled
        # yet). LIMITED + GOOD still get per-feature cards — they're
        # progress signals worth seeing on their own.
        if tier in ("GREAT", "USELESS"):
            return None
        tier_emoji = {
            "USELESS": "🔴",
            "LIMITED": "🟠",
            "GOOD": "🟢",
        }.get(tier, "⚪")
        next_step = recipe.get("next_step", "")
        scenarios: list[str] = list(recipe.get("scenarios", []))
        # Title: tier badge + feature name + one-line action so the
        # user sees what to do at a glance, without expanding the
        # payload. The action is omitted for GOOD/LIMITED tiers
        # where nothing's urgent.
        if tier == "USELESS" and next_step:
            title = (
                f"{tier_emoji} {recipe['name']}: USELESS — {next_step}"
            )
        else:
            title = f"{tier_emoji} {recipe['name']}: {tier}"
        # Explanation: full advice + concrete scenarios this feature
        # would unlock. Renders under the title without a click so the
        # user understands WHY this is worth fixing.
        explanation_parts: list[str] = [advice]
        if scenarios and tier != "GOOD":
            explanation_parts.append("")
            explanation_parts.append("What this unlocks:")
            for s in scenarios:
                explanation_parts.append(f"  • {s}")
        explanation = "\n".join(explanation_parts)
        confidence = {
            "USELESS": 0.95,  # we are sure this needs fixing
            "LIMITED": 0.7,
            "GOOD": 0.5,
        }.get(tier, 0.3)
        fingerprint = {
            "kind": "setup_quality_feature",
            "feature_key": recipe["feature_key"],
        }
        payload = {
            "feature": recipe["name"],
            "feature_key": recipe["feature_key"],
            "tier": tier,
            "details": details,
            "advice": advice,
            "next_step": next_step,
            "scenarios_unlocked": scenarios,
            # v1.5.11: structured deep-link so the setup-guide card
            # can render a real button instead of leaving the user
            # to navigate by prose.
            "setup_url": recipe.get("setup_url"),
            "setup_url_label": recipe.get("setup_url_label"),
            "setup_url_external": bool(recipe.get("setup_url_external")),
        }
        return Insight(
            id=Insight.compute_id(InsightKind.PATTERN_OBSERVATION, fingerprint),
            kind=InsightKind.PATTERN_OBSERVATION,
            detector=self.name,
            area_id=None,
            title=title,
            confidence=round(confidence, 3),
            fingerprint=fingerprint,
            payload=payload,
            payload_format="report",
            explanation=explanation,
            created_at=datetime.now(tz=UTC),
        )

    def _build_summary_insight(
        self,
        per_feature_tiers: list[tuple[str, str]],
        per_feature_full: (
            list[tuple[dict[str, Any], str, str, list[str]]] | None
        ) = None,
    ) -> Insight | None:
        if not per_feature_tiers:
            return None
        n = len(per_feature_tiers)
        counts = {"USELESS": 0, "LIMITED": 0, "GOOD": 0, "GREAT": 0}
        for _, tier in per_feature_tiers:
            counts[tier] = counts.get(tier, 0) + 1
        # Weighted score 0..1
        score = (
            counts["LIMITED"] * 0.33
            + counts["GOOD"] * 0.66
            + counts["GREAT"] * 1.0
        ) / max(1, n)

        # If everything is GREAT, suppress the rollup entirely — there's
        # nothing actionable here, and the panel doesn't need a "100%
        # all good" badge cluttering it.
        if counts["USELESS"] == 0 and counts["LIMITED"] == 0:
            return None

        # USELESS items are no longer their own cards. Surface them
        # INLINE in the rollup so the user sees the actionable
        # next-steps in one place.
        useless_items: list[tuple[str, str]] = []  # (feature, next_step)
        # v1.5.11: structured per-feature data for the setup-guide
        # frontend body. The dialog renders each entry as a card
        # with tier badge, scenarios, next-step text + deeplink
        # button. Includes ALL features (not just USELESS) so the
        # user sees what's already wired AND what to add.
        setup_steps: list[dict[str, Any]] = []
        if per_feature_full:
            for recipe, tier, advice, details in per_feature_full:
                if tier == "USELESS":
                    useless_items.append(
                        (recipe["name"], recipe.get("next_step", ""))
                    )
                setup_steps.append(
                    {
                        "feature": recipe["name"],
                        "feature_key": recipe["feature_key"],
                        "tier": tier,
                        "advice": advice,
                        "next_step": recipe.get("next_step", ""),
                        "scenarios": list(recipe.get("scenarios", [])),
                        "setup_url": recipe.get("setup_url"),
                        "setup_url_label": recipe.get("setup_url_label"),
                        "setup_url_external": bool(
                            recipe.get("setup_url_external")
                        ),
                        # v1.5.33: per-check detail strings (e.g.
                        # "1 GPS device_tracker(s)", "12 areas with
                        # ≥1 entity"). Card renders these so users
                        # can see WHICH signals are wired, not just
                        # the rolled-up tier verdict.
                        "signals": list(details),
                    }
                )

        # Title leads with the count of fixable gaps — most actionable
        # framing. Falls back to the old score-only title when nothing
        # is fixable (LIMITED-only setups).
        #
        # Wording note: "Setup completeness" not "Setup health".
        # USELESS in this detector means "optional integration not
        # wired", not "your install is broken". A user with 1 GREAT
        # feature and 3 USELESS sees 25% — labelling that "health"
        # made the install look unwell when it was actually fine and
        # just missing optional add-ons. followup.
        wired = counts["GOOD"] + counts["GREAT"]
        partial = counts["LIMITED"]
        if useless_items:
            title = (
                f"⚙️ Setup completeness {score*100:.0f}% — "
                f"{wired} of {n} wired, {len(useless_items)} setup step"
                f"{'s' if len(useless_items) > 1 else ''} would unlock more."
            )
        else:
            title = (
                f"⚙️ Setup completeness {score*100:.0f}% — "
                f"{wired} of {n} wired, {partial} could be improved."
            )

        # Explanation leads with WHAT'S WORKING (so the user doesn't
        # read "25%" and assume their install is broken), then lists
        # the unlock steps for unconfigured features.
        lines: list[str] = []
        wired_count = counts["GOOD"] + counts["GREAT"]
        if wired_count:
            lines.append(
                f"Working: {wired_count} feature"
                f"{'s' if wired_count > 1 else ''} wired and producing "
                "insights."
            )
        if counts["LIMITED"]:
            if lines:
                lines.append("")
            lines.append(
                f"In progress: {counts['LIMITED']} feature"
                f"{'s' if counts['LIMITED'] > 1 else ''} "
                "(see the per-feature card below for next step)."
            )
        if useless_items:
            if lines:
                lines.append("")
            lines.append(
                "Optional add-ons not yet configured "
                "(each is one setup step):"
            )
            for feature, step in useless_items:
                if step:
                    lines.append(f"  • {feature} — {step}")
                else:
                    lines.append(f"  • {feature}")
        explanation = "\n".join(lines)

        fingerprint = {"kind": "setup_quality_summary"}
        payload = {
            "score": round(score, 3),
            "tier_counts": counts,
            "features": [
                {"feature": name, "tier": tier}
                for name, tier in per_feature_tiers
            ],
            "useless_next_steps": [
                {"feature": f, "next_step": s} for f, s in useless_items
            ],
            # v1.5.11: full per-feature setup-guide data. The
            # frontend's setup_quality-specific dialog body renders
            # this as a guided checklist with deeplink buttons.
            "setup_steps": setup_steps,
            "advice": (
                "Setup completeness scores the OPTIONAL add-ons that "
                "unlock additional detectors — not the health of your "
                "current install. Your wired features are producing "
                "insights normally; each 'Optional add-ons' item below "
                "is a one-step change that would activate another "
                "detector family."
            ),
        }
        return Insight(
            id=Insight.compute_id(InsightKind.PATTERN_OBSERVATION, fingerprint),
            kind=InsightKind.PATTERN_OBSERVATION,
            detector=self.name,
            area_id=None,
            title=title,
            # Slightly lower than the per-feature confidence so the
            # rollup sorts BELOW any LIMITED/GOOD per-feature cards
            # when sorted by confidence (those are more actionable).
            confidence=0.6 if useless_items else 0.4,
            fingerprint=fingerprint,
            payload=payload,
            payload_format="report",
            explanation=explanation,
            created_at=datetime.now(tz=UTC),
        )
