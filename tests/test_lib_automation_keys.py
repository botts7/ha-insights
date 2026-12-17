"""#131: automations saved in the current UI-editor format.

HA's UI editor saves `triggers:` / `conditions:` / `actions:`,
`trigger: time` inside triggers and `action: light.turn_on` inside
steps. The automation component's raw_config keeps those names, so the
loader normalises them to the older names the detectors read, keeping
the as-saved config for code that writes back (audit fixes).
"""
from __future__ import annotations

import copy
import threading
from types import SimpleNamespace

import pytest

from custom_components.ha_insights.apply.conflict_scanner import (
    _extract_target_entities,
    _targets_per_step,
)
from custom_components.ha_insights.apply.validator import validate_automation
from custom_components.ha_insights.audit.fixes import apply_deterministic_fixes
from custom_components.ha_insights.audit.packet import redundant_by_container
from custom_components.ha_insights.lib.automation_keys import (
    ORIGINAL_KEY,
    flatten_actions,
    normalize_automation,
    original_config,
    step_service,
    top_level_key,
    trigger_platform,
)

# Saved by the UI editor (HA 2024.10+).
UI_SAVED = {
    "id": "1734000000000",
    "alias": "Porch light at dusk",
    "description": "",
    "triggers": [
        {"trigger": "time", "at": "18:30:00"},
        {"trigger": "state", "entity_id": "binary_sensor.porch_motion", "to": "on"},
    ],
    "conditions": [{"condition": "sun", "after": "sunset"}],
    "actions": [
        {"action": "light.turn_on", "target": {"entity_id": "light.porch"}},
        {
            "choose": [
                {
                    "conditions": [
                        {"condition": "state", "entity_id": "input_boolean.guests", "state": "on"}
                    ],
                    "sequence": [
                        {"action": "light.turn_on", "target": {"entity_id": "light.hall"}}
                    ],
                }
            ],
            "default": [{"action": "script.goodnight"}],
        },
        {
            "wait_for_trigger": [
                {"trigger": "state", "entity_id": "binary_sensor.door", "to": "off"}
            ]
        },
    ],
    "mode": "single",
}

# The same automation in the pre-2024.8 style.
LEGACY = {
    "id": "1",
    "alias": "Old style",
    "trigger": [{"platform": "time", "at": "06:45:00"}],
    "condition": [],
    "action": [{"service": "light.turn_on", "target": {"entity_id": "light.kitchen"}}],
    "mode": "single",
}


# ---------- normalize_automation ----------------------------------------


def test_ui_saved_automation_reads_like_legacy() -> None:
    norm = normalize_automation(UI_SAVED)
    assert "triggers" not in norm and "actions" not in norm and "conditions" not in norm
    assert norm["trigger"][0] == {"platform": "time", "at": "18:30:00"}
    assert norm["trigger"][1]["platform"] == "state"
    assert norm["condition"] == [{"condition": "sun", "after": "sunset"}]
    assert norm["action"][0]["service"] == "light.turn_on"
    assert "action" not in norm["action"][0]
    nested = norm["action"][1]["choose"][0]["sequence"][0]
    assert nested["service"] == "light.turn_on"
    assert norm["action"][1]["default"][0]["service"] == "script.goodnight"
    assert norm["action"][2]["wait_for_trigger"][0]["platform"] == "state"


def test_normalize_keeps_the_original_and_never_mutates_it() -> None:
    before = copy.deepcopy(UI_SAVED)
    norm = normalize_automation(UI_SAVED)
    assert UI_SAVED == before
    assert norm[ORIGINAL_KEY] == before
    assert original_config(norm) is UI_SAVED
    # normalising twice still points at the user's config, not a copy
    assert original_config(normalize_automation(norm)) is UI_SAVED


def test_legacy_automation_is_unchanged() -> None:
    norm = normalize_automation(LEGACY)
    assert {k: v for k, v in norm.items() if k != ORIGINAL_KEY} == LEGACY


def test_mixed_2024_8_style() -> None:
    """2024.8 and 2024.9 saved singular top-level keys but
    `action: light.turn_on` steps."""
    raw = {
        "alias": "mixed",
        "trigger": [{"platform": "state", "entity_id": "switch.a"}],
        "action": [{"action": "light.turn_off", "target": {"entity_id": "light.a"}}],
    }
    norm = normalize_automation(raw)
    assert norm["action"] == [{"service": "light.turn_off", "target": {"entity_id": "light.a"}}]


def test_grouped_triggers_are_flattened() -> None:
    raw = {
        "alias": "grouped",
        "triggers": [
            {"triggers": [
                {"trigger": "time", "at": "07:00:00"},
                {"trigger": "sun", "event": "sunrise"},
            ]},
        ],
        "actions": [],
    }
    assert normalize_automation(raw)["trigger"] == [
        {"platform": "time", "at": "07:00:00"},
        {"platform": "sun", "event": "sunrise"},
    ]


def test_nested_blocks_all_normalised() -> None:
    raw = {
        "alias": "nested",
        "actions": [
            {
                "if": [],
                "then": [{"action": "light.turn_on"}],
                "else": [{"action": "light.turn_off"}],
            },
            {"parallel": [{"action": "switch.turn_on"}, {"sequence": [{"action": "fan.turn_on"}]}]},
            {"repeat": {"count": 2, "sequence": [{"action": "cover.open_cover"}]}},
        ],
    }
    steps = flatten_actions(normalize_automation(raw)["action"])
    services = sorted(step_service(s) for s in steps if step_service(s))
    assert services == [
        "cover.open_cover", "fan.turn_on", "light.turn_off", "light.turn_on", "switch.turn_on",
    ]


# ---------- helpers -----------------------------------------------------


def test_helpers_read_either_style() -> None:
    assert top_level_key(UI_SAVED, "action") == "actions"
    assert top_level_key(UI_SAVED, "trigger") == "triggers"
    assert top_level_key(LEGACY, "action") == "action"
    assert top_level_key({}, "trigger") == "trigger"
    assert trigger_platform({"trigger": "time"}) == "time"
    assert trigger_platform({"platform": "time"}) == "time"
    assert trigger_platform("nope") is None
    assert step_service({"action": "light.turn_on"}) == "light.turn_on"
    assert step_service({"service": "light.turn_on"}) == "light.turn_on"
    assert step_service({"delay": 5}) is None


# ---------- target extraction ------------------------------------------


def test_targets_found_in_nested_blocks_not_in_conditions() -> None:
    norm = normalize_automation(UI_SAVED)
    assert _extract_target_entities(norm["action"]) == {"light.porch", "light.hall"}


def test_condition_step_entity_is_not_a_target() -> None:
    actions = [
        {"condition": "state", "entity_id": "binary_sensor.door", "state": "on"},
        {"service": "light.turn_on", "data": {"entity_id": "light.a, light.b"}},
    ]
    assert _extract_target_entities(actions) == {"light.a", "light.b"}


def test_targets_per_step_keeps_branches_apart() -> None:
    actions = [
        {"choose": [
            {"conditions": [], "sequence": [
                {"service": "light.turn_off", "target": {"entity_id": "light.group"}},
            ]},
        ],
         "default": [{"service": "light.turn_on", "target": {"entity_id": "light.member"}}]},
    ]
    assert {"light.group"} in _targets_per_step(actions)
    assert {"light.member"} in _targets_per_step(actions)
    assert {"light.group", "light.member"} not in _targets_per_step(actions)


# ---------- audit fixes write back in the user's style -------------------


def test_trigger_drift_fix_keeps_ui_keys() -> None:
    raw = {
        "alias": "UI time",
        "triggers": [{"trigger": "time", "at": "18:30"}],
        "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.porch"}}],
    }
    refined, summaries = apply_deterministic_fixes(
        original_config(normalize_automation(raw)),
        [{"kind": "trigger_time_drift", "metrics": {"trigger_time": "18:30", "delta_min": 20}}],
    )
    assert summaries
    assert refined["triggers"] == [{"trigger": "time", "at": "18:50"}]
    assert "trigger" not in refined and ORIGINAL_KEY not in refined
    assert refined["actions"][0]["action"] == "light.turn_on"
    assert raw["triggers"][0]["at"] == "18:30"  # input untouched


def test_redundant_target_fix_reaches_nested_ui_steps() -> None:
    raw = {
        "alias": "UI nested",
        "triggers": [{"trigger": "time", "at": "23:00:00"}],
        "actions": [
            {"if": [], "then": [
                {"action": "light.turn_off",
                 "target": {"entity_id": ["light.tv_group", "light.tv_left"]}},
            ]},
        ],
    }
    refined, summaries = apply_deterministic_fixes(
        raw,
        [{"kind": "redundant_target",
          "metrics": {"container": "light.tv_group", "redundant_members": ["light.tv_left"]}}],
    )
    assert summaries
    assert refined["actions"][0]["then"][0]["target"]["entity_id"] == "light.tv_group"


# ---------- the loader normalises ---------------------------------------


@pytest.mark.asyncio
async def test_loader_returns_normalised_automations(tmp_path) -> None:
    from custom_components.ha_insights.detectors import (
        _entities_acted_on,
        _load_existing_automations,
    )

    async def _executor(func, *args):
        return func(*args)

    hass = SimpleNamespace(
        data={"automation": SimpleNamespace(entities=[
            SimpleNamespace(raw_config=copy.deepcopy(UI_SAVED)),
            SimpleNamespace(raw_config=copy.deepcopy(LEGACY)),
        ])},
        config=SimpleNamespace(config_dir=str(tmp_path)),
        async_add_executor_job=_executor,
    )
    autos = await _load_existing_automations(hass)
    assert [a["alias"] for a in autos] == ["Porch light at dusk", "Old style"]
    assert autos[0]["trigger"][0]["platform"] == "time"
    assert autos[0]["action"][0]["service"] == "light.turn_on"
    assert original_config(autos[0])["actions"][0]["action"] == "light.turn_on"
    assert _entities_acted_on(autos) == {"light.porch", "light.hall", "light.kitchen"}


# ---------- review follow-ups -------------------------------------------


def test_ui_style_fix_passes_the_apply_validator() -> None:
    """The fixed automation keeps the UI spelling, and Apply validates it
    before writing. Validation must accept that spelling."""
    raw = {
        "alias": "UI time",
        "triggers": [{"trigger": "time", "at": "18:30"}],
        "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.porch"}}],
        "mode": "single",
    }
    refined, _ = apply_deterministic_fixes(
        raw,
        [{"kind": "trigger_time_drift", "metrics": {"trigger_time": "18:30", "delta_min": 20}}],
    )
    assert validate_automation(refined) == []
    assert validate_automation(LEGACY) == []
    assert validate_automation({"alias": "empty"}) == ["missing 'trigger'", "missing 'action'"]


def test_normalize_does_not_copy_leaves() -> None:
    """No deepcopy: objects that can't be copied (HA can leave odd ones
    in raw_config) pass through, and the input is still untouched."""
    lock = threading.Lock()
    raw = {
        "alias": "odd",
        "triggers": {"trigger": "time", "at": "07:00:00"},
        "actions": [{"action": "light.turn_on", "data": {"obj": lock}}],
    }
    norm = normalize_automation(raw)
    assert norm["action"][0]["data"]["obj"] is lock
    # a single trigger dict stays a dict (validator still reports it)
    assert norm["trigger"] == {"platform": "time", "at": "07:00:00"}
    assert raw["actions"][0] == {"action": "light.turn_on", "data": {"obj": lock}}


def test_disabled_steps_do_not_count() -> None:
    actions = [
        {"service": "light.turn_on", "target": {"entity_id": "light.on"}},
        {"enabled": False, "service": "light.turn_off", "target": {"entity_id": "light.off"}},
        {"enabled": False, "sequence": [
            {"service": "light.turn_off", "target": {"entity_id": "light.nested"}},
        ]},
    ]
    assert _extract_target_entities(actions) == {"light.on"}


def test_redundant_members_merged_across_steps() -> None:
    """Two steps each target the group with a different member: both
    members are reported against the group once."""
    container_map = {"light.group": frozenset({"light.a", "light.b"})}
    steps = [
        {"light.group", "light.a"},
        {"light.group", "light.b"},
        {"light.a", "light.b"},  # members without the group: fine
    ]
    assert redundant_by_container(steps, container_map) == {
        "light.group": {"light.a", "light.b"},
    }


def test_audit_packet_sees_ui_saved_automation() -> None:
    """End to end: a UI-saved automation, normalised by the loader, gets
    a redundant-target observation, and the packet carries the
    as-saved YAML for the fix."""
    from custom_components.ha_insights.audit.packet import (
        OBS_REDUNDANT_TARGET,
        build_audit_packet,
    )

    raw = {
        "id": "tv",
        "alias": "TV lights off",
        "triggers": [{"trigger": "time", "at": "23:30:00"}],
        "actions": [
            {"if": [], "then": [
                {"action": "light.turn_off",
                 "target": {"entity_id": ["light.tv_group", "light.tv_left"]}},
            ]},
        ],
    }
    from custom_components.ha_insights.detectors.hierarchy import EntityHierarchy

    hierarchy = EntityHierarchy(
        members_of={"light.tv_group": frozenset({"light.tv_left", "light.tv_right"})},
    )
    packet = build_audit_packet(
        normalize_automation(raw), buffer=None, hierarchy=hierarchy,
    )
    kinds = [o.kind for o in packet.observations]
    assert OBS_REDUNDANT_TARGET in kinds
    assert packet.automation_yaml is raw
