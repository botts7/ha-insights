"""_entities_acted_on — which entities count as "already automated".

Detectors that suggest new automations skip any entity an existing
automation already acts on. These tests pin the automation shapes HA
actually loads: the plural ``actions:`` key the UI editor has written
since 2024.10, actions nested in choose / if / sequence / parallel /
repeat blocks, and ``data: entity_id`` service calls.
"""
from __future__ import annotations

from custom_components.ha_insights.detectors import _entities_acted_on


def _off(entity_id: str, *, key: str = "target") -> dict:
    if key == "target":
        return {
            "action": "input_boolean.turn_off",
            "target": {"entity_id": entity_id},
        }
    return {"action": "input_boolean.turn_off", "data": {"entity_id": entity_id}}


def test_legacy_singular_action_key_still_read() -> None:
    auto = {
        "alias": "old",
        "action": [
            {"service": "light.turn_off", "target": {"entity_id": "light.a"}}
        ],
    }
    assert _entities_acted_on([auto]) == {"light.a"}


def test_plural_actions_key_is_read() -> None:
    auto = {"alias": "ui", "actions": [_off("input_boolean.cast")]}
    assert _entities_acted_on([auto]) == {"input_boolean.cast"}


def test_data_entity_id_is_read() -> None:
    auto = {"alias": "d", "actions": [_off("input_boolean.cast", key="data")]}
    assert _entities_acted_on([auto]) == {"input_boolean.cast"}


def test_comma_separated_entity_ids_are_split() -> None:
    auto = {"alias": "c", "actions": [_off("light.a, light.b")]}
    assert _entities_acted_on([auto]) == {"light.a", "light.b"}


def test_nested_blocks_are_walked() -> None:
    auto = {
        "alias": "nested",
        "actions": [
            {
                "choose": [
                    {"conditions": [], "sequence": [_off("light.choose")]}
                ],
                "default": [_off("light.default")],
            },
            {
                "if": [{"condition": "state", "entity_id": "sun.sun", "state": "below_horizon"}],
                "then": [_off("light.then")],
                "else": [_off("light.else")],
            },
            {"sequence": [_off("light.sequence")]},
            {
                "parallel": [
                    _off("light.parallel"),
                    {"sequence": [_off("light.parallel_seq")]},
                ]
            },
            {"repeat": {"count": 2, "sequence": [_off("light.repeat")]}},
        ],
    }
    assert _entities_acted_on([auto]) == {
        "light.choose",
        "light.default",
        "light.then",
        "light.else",
        "light.sequence",
        "light.parallel",
        "light.parallel_seq",
        "light.repeat",
    }


def test_conditions_and_wait_triggers_are_not_acted_on() -> None:
    auto = {
        "alias": "reads only",
        "actions": [
            {
                "choose": [
                    {
                        "conditions": [
                            {"condition": "state", "entity_id": "binary_sensor.door", "state": "on"}
                        ],
                        "sequence": [_off("light.hall")],
                    }
                ]
            },
            {
                "wait_for_trigger": [
                    {"trigger": "state", "entity_id": "binary_sensor.motion", "to": "off"}
                ]
            },
        ],
    }
    assert _entities_acted_on([auto]) == {"light.hall"}


def test_no_automations_is_empty() -> None:
    assert _entities_acted_on([]) == frozenset()
    assert _entities_acted_on([{"alias": "no actions"}]) == frozenset()
