"""Read automations saved in either HA key style (issue #131).

HA renamed the automation keys and the UI editor saves the new names:

  ==============================  ==============================  =========
  Old (what most of our code      Current (UI editor)             Since
  reads)
  ==============================  ==============================  =========
  ``trigger`` / ``condition`` /   ``triggers`` / ``conditions`` /  2024.10
  ``action`` (top level)          ``actions``
  ``platform: time`` (trigger)    ``trigger: time``               2024.10
  ``service: light.turn_off``     ``action: light.turn_off``      2024.8
  ==============================  ==============================  =========

The automation component's ``raw_config`` is the dict as saved, before
HA's own renaming, so readers see whichever style the user wrote.

``normalize_automation`` returns a copy in the OLD style that the
detectors read, with the as-saved original under ``ORIGINAL_KEY`` so
code that writes back (audit fixes) can keep the user's style. The
helpers below it read either style directly.
"""
from __future__ import annotations

from typing import Any

# Where normalize_automation keeps the as-saved config. Underscore keys
# are stripped before anything is written to automations.yaml.
ORIGINAL_KEY = "_original_config"

_TOP_LEVEL_RENAMES = (
    ("triggers", "trigger"),
    ("conditions", "condition"),
    ("actions", "action"),
)

# Keys under which HA script syntax nests further action lists.
_NESTED_ACTION_KEYS = ("sequence", "default", "then", "else", "parallel")

# Guards against pathological nesting (or a self-referencing YAML anchor).
_MAX_DEPTH = 32


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def original_config(automation: dict[str, Any]) -> dict[str, Any]:
    """The automation as the user saved it (the input itself when it
    wasn't produced by ``normalize_automation``)."""
    original = automation.get(ORIGINAL_KEY)
    return original if isinstance(original, dict) else automation


def top_level_key(automation: dict[str, Any], old_key: str) -> str:
    """Which spelling of a top-level key this automation uses.

    ``old_key`` is ``trigger``, ``condition`` or ``action``. Returns the
    plural form when that is what the automation has, else ``old_key``
    (also when neither is present, so a writer adds the old form,
    which every HA version accepts).
    """
    plural = old_key + "s"
    if plural in automation and old_key not in automation:
        return plural
    return old_key


def trigger_platform(trigger: Any) -> str | None:
    """``platform`` of one trigger, in either style."""
    if not isinstance(trigger, dict):
        return None
    value = trigger.get("platform", trigger.get("trigger"))
    return value if isinstance(value, str) else None


def step_service(step: Any) -> str | None:
    """Service an action step calls, in either style."""
    if not isinstance(step, dict):
        return None
    value = step.get("service", step.get("action"))
    return value if isinstance(value, str) else None


def is_disabled(step: Any) -> bool:
    """A step or trigger the user switched off (``enabled: false``)."""
    return isinstance(step, dict) and step.get("enabled") is False


def flatten_actions(actions: Any, depth: int = 0) -> list[dict[str, Any]]:
    """Every enabled action dict in ``actions``, including ones nested in
    ``choose`` / ``default`` / ``if-then-else`` / ``sequence`` /
    ``parallel`` / ``repeat`` blocks. Conditions and
    ``wait_for_trigger`` are not actions and aren't walked. A disabled
    step (``enabled: false``) is skipped with everything nested in it.
    """
    if depth > _MAX_DEPTH:
        return []
    out: list[dict[str, Any]] = []
    for step in _as_list(actions):
        if not isinstance(step, dict) or is_disabled(step):
            continue
        out.append(step)
        for key in _NESTED_ACTION_KEYS:
            if key in step:
                out.extend(flatten_actions(step[key], depth + 1))
        for option in _as_list(step.get("choose")):
            if isinstance(option, dict):
                out.extend(flatten_actions(option.get("sequence"), depth + 1))
        repeat = step.get("repeat")
        if isinstance(repeat, dict):
            out.extend(flatten_actions(repeat.get("sequence"), depth + 1))
    return out


# Normalisation builds new containers along the way and never mutates
# its input. Leaves (targets, data, conditions) are shared, not copied:
# no deepcopy, so it is cheap and can't choke on objects HA left in
# raw_config.


def _normalize_trigger(trig: Any) -> Any:
    if (
        isinstance(trig, dict)
        and "platform" not in trig
        and isinstance(trig.get("trigger"), str)
    ):
        new = dict(trig)
        new["platform"] = new.pop("trigger")
        return new
    return trig


def _normalize_triggers(triggers: Any, depth: int = 0) -> Any:
    """Same shape back (list stays list, single dict stays dict)."""
    if depth > _MAX_DEPTH or not isinstance(triggers, list):
        return _normalize_trigger(triggers)
    out: list[Any] = []
    for trig in triggers:
        # 2024.10 also allows grouping: `- triggers: [...]` inside a
        # trigger list. Flatten it.
        if (
            isinstance(trig, dict)
            and "triggers" in trig
            and "platform" not in trig
            and "trigger" not in trig
        ):
            out.extend(_as_list(_normalize_triggers(trig["triggers"], depth + 1)))
            continue
        out.append(_normalize_trigger(trig))
    return out


def _normalize_step(step: Any, depth: int) -> Any:
    if not isinstance(step, dict):
        return step
    new = dict(step)
    if "service" not in new and isinstance(new.get("action"), str):
        new["service"] = new.pop("action")
    if "wait_for_trigger" in new:
        new["wait_for_trigger"] = _normalize_triggers(new["wait_for_trigger"])
    for key in _NESTED_ACTION_KEYS:
        if key in new:
            new[key] = _normalize_steps(new[key], depth + 1)
    choose = new.get("choose")
    if choose is not None:
        def _option(option: Any) -> Any:
            if isinstance(option, dict) and "sequence" in option:
                option = {**option, "sequence": _normalize_steps(option["sequence"], depth + 1)}
            return option

        new["choose"] = (
            [_option(o) for o in choose] if isinstance(choose, list) else _option(choose)
        )
    repeat = new.get("repeat")
    if isinstance(repeat, dict) and "sequence" in repeat:
        new["repeat"] = {**repeat, "sequence": _normalize_steps(repeat["sequence"], depth + 1)}
    return new


def _normalize_steps(actions: Any, depth: int = 0) -> Any:
    """``action: domain.service`` to ``service:`` at any depth, and
    ``wait_for_trigger`` normalised. Same shape back."""
    if depth > _MAX_DEPTH:
        return actions
    if isinstance(actions, list):
        return [_normalize_step(step, depth) for step in actions]
    return _normalize_step(actions, depth)


def normalize_automation(raw: dict[str, Any]) -> dict[str, Any]:
    """Copy of ``raw`` in the old key style, original under ORIGINAL_KEY.

    Never mutates ``raw``. An automation already in the old style comes
    back equal to itself (plus ORIGINAL_KEY).
    """
    out = {k: v for k, v in raw.items() if k != ORIGINAL_KEY}
    for new, old in _TOP_LEVEL_RENAMES:
        if new in out and old not in out:
            out[old] = out.pop(new)
    if "trigger" in out:
        out["trigger"] = _normalize_triggers(out["trigger"])
    if "action" in out:
        out["action"] = _normalize_steps(out["action"])
    out[ORIGINAL_KEY] = original_config(raw)
    return out
