"""Conflict scanner — detect overlap with existing automations before apply.

Algorithm:
  - **Time-trigger overlap** on the same target entity = conflict
    (Time window: +/- 10 minutes by default; entity match: same
    entity_id in both action targets)
  - **State-trigger overlap** on the same source entity = conflict
    (Two automations both firing on `state(entity_id) -> X` would
    cascade; we flag this so the user can decide whether to consolidate)
  - **Cross-trigger shadow** (#114): a schedule-driven side vs an
    event-driven side (state / numeric_state / template / zone /
    device) calling the SAME service on an overlapping target =
    conflict. Catches "motion turns on these lights every evening"
    shadowing a learned clock-time insight for the same lights.
"""
from __future__ import annotations

from typing import Any

from ..insight import Insight

DEFAULT_TIME_WINDOW_MIN = 10


def find_conflicts(
    insight: Insight,
    existing_automations: list[dict[str, Any]],
    *,
    time_window_min: int = DEFAULT_TIME_WINDOW_MIN,
    members_of: dict[str, frozenset[str]] | None = None,
) -> list[str]:
    """Return identifiers of existing automations that overlap with this insight.

    Identifier preference: 'id' field, then 'alias', then 'unknown'. Caller
    can use the returned list to attach `conflicts_with` on the Insight or
    to suppress emission entirely.

    v1.5.24: if `members_of` is supplied (HA's group → members map +
    scene → entity-list map from hierarchy), we expand group/scene
    entity_ids to their members before set-comparing action targets.
    This catches the case where the insight proposes targeting a group
    (`light.backyard_garden_lights`) but the existing automation
    targets the individual members (`light.deck_01, light.deck_02, …`)
    OR a scene (`scene.evening_garden`) that contains those entities.
    Previously these went undetected — same intent, different target
    surface.
    """
    if insight.payload_format != "automation":
        return []

    from ..lib.automation_keys import normalize_automation

    # Our own payloads can be in either style too (audit fixes keep the
    # user's `triggers:` / `actions:`, #131).
    candidate = (
        normalize_automation(insight.payload)
        if isinstance(insight.payload, dict)
        else insight.payload
    )
    conflicts: list[str] = []
    for existing in existing_automations:
        if _automations_overlap(
            candidate, existing, time_window_min, members_of=members_of
        ):
            ident = (
                existing.get("id")
                or existing.get("alias")
                or "unknown"
            )
            conflicts.append(str(ident))
    return conflicts


def _expand_groups_and_scenes(
    entities: set[str],
    members_of: dict[str, frozenset[str]] | None,
) -> set[str]:
    """Expand each entity_id to include its members if it's a container
    (group / scene / group_light). The container itself stays in the
    set — both forms count as "this automation targets X."

    With no `members_of` map, returns the set unchanged (legacy behavior).
    """
    if not members_of:
        return entities
    out = set(entities)
    for eid in list(entities):
        members = members_of.get(eid)
        if members:
            out.update(members)
    return out


def _automations_overlap(
    a: dict[str, Any],
    b: dict[str, Any],
    time_window_min: int,
    *,
    members_of: dict[str, frozenset[str]] | None = None,
) -> bool:
    """Detect overlap between two automations: target + trigger pattern.

    All checks require BOTH trigger overlap AND action-target overlap.
    Without the action check we'd flag any two automations triggered by
    the same entity as conflicts — but two automations on `motion -> on`
    that turn on different things (light vs notification vs scene) are
    independent, not duplicates.

    Trigger overlap branches (in order of strictness):
      1. Time-trigger: both `platform: time`, time strings within ±N min
      2. State-trigger: same source entity_id + target state
      3. Schedule-like fallback: both triggers are schedule-y in any way
         (time / time_pattern / sun / calendar / template), targets match.
         This catches morning-routine automations triggered by `sun`
         that the user reports as "missing" because the streak detector
         sees the resulting state change at a fixed clock time but the
         automation triggers on a celestial event.
    """
    a_triggers = _as_list(a.get("trigger"))
    b_triggers = _as_list(b.get("trigger"))
    a_entities = _extract_target_entities(a.get("action", []))
    b_entities = _extract_target_entities(b.get("action", []))
    # v1.5.24: expand both sides to include group / scene members.
    # `light.backyard_garden_lights` (a group) intersects with an
    # automation that targets any of its 6 members. Same intent —
    # different target surface. With no members_of map, this is a
    # no-op (legacy literal-set behavior).
    a_expanded = _expand_groups_and_scenes(a_entities, members_of)
    b_expanded = _expand_groups_and_scenes(b_entities, members_of)
    target_overlap = bool(a_expanded & b_expanded)
    if not target_overlap:
        # Different action targets = different intent. No conflict.
        return False

    # Time-trigger overlap: same trigger time AND same target entity
    for at in a_triggers:
        if not isinstance(at, dict) or at.get("platform") != "time":
            continue
        for bt in b_triggers:
            if not isinstance(bt, dict) or bt.get("platform") != "time":
                continue
            if _times_close(at.get("at"), bt.get("at"), time_window_min):
                return True

    # State-trigger overlap: same trigger signature AND same target entity.
    a_states = _state_trigger_signatures(a_triggers)
    b_states = _state_trigger_signatures(b_triggers)
    if a_states & b_states:
        return True

    # If both sides ONLY use `platform: time`, the time-window check above
    # was definitive — don't fall through to the schedule-like fallback.
    # The fallback exists for cross-platform cases (time vs sun, calendar
    # vs time_pattern) where exact times can't be compared statically.
    if _all_platform_time(a_triggers) and _all_platform_time(b_triggers):
        return False

    # Schedule-like fallback: when target overlaps AND BOTH automations
    # have a schedule-driven trigger of any kind, we can't compare exact
    # times (the existing automation triggers on sun, the insight on a
    # learned clock time), but the intent is the same. Flag as conflict.
    if _has_schedule_like_trigger(a_triggers) and _has_schedule_like_trigger(
        b_triggers
    ):
        return True

    # Cross-trigger shadow (#114): one side is schedule-driven (the
    # learned clock-time insight), the other event-driven (motion /
    # presence / numeric_state / template / zone / device). The streak
    # detector sees "these lights turn on at ~17:34 daily" — but the
    # cause IS the user's motion automation, which no branch above can
    # match (state sigs compare source entities; the schedule fallback
    # needs schedule-y triggers on BOTH sides). Target overlap alone
    # would flag far too much ("motion → light on" vs "22:00 → same
    # light OFF" are complementary, not duplicates), so this branch
    # additionally requires the SAME service on an overlapping target.
    if (
        _has_schedule_like_trigger(a_triggers)
        and _has_event_driven_trigger(b_triggers)
    ) or (
        _has_event_driven_trigger(a_triggers)
        and _has_schedule_like_trigger(b_triggers)
    ):
        a_services = _extract_service_targets(a.get("action", []))
        b_services = _extract_service_targets(b.get("action", []))
        for service, a_ents in a_services.items():
            b_ents = b_services.get(service)
            if not b_ents:
                continue
            if _expand_groups_and_scenes(
                a_ents, members_of
            ) & _expand_groups_and_scenes(b_ents, members_of):
                return True

    return False


def _all_platform_time(triggers: list[Any]) -> bool:
    """True when every trigger in the list is `platform: time`.

    Lets the caller skip the schedule-like fallback for a same-platform,
    directly-comparable pair where the time-window check is authoritative.
    """
    if not triggers:
        return False
    return all(
        isinstance(t, dict) and t.get("platform") == "time" for t in triggers
    )


_SCHEDULE_LIKE_PLATFORMS: frozenset[str] = frozenset(
    {
        "time",
        "time_pattern",
        "sun",
        "calendar",
        "homeassistant",  # startup / shutdown trigger
    }
)


def _has_schedule_like_trigger(triggers: list[Any]) -> bool:
    """Whether any trigger fires on a schedule-driven event."""
    for t in triggers:
        if isinstance(t, dict) and t.get("platform") in _SCHEDULE_LIKE_PLATFORMS:
            return True
    return False


_EVENT_DRIVEN_PLATFORMS: frozenset[str] = frozenset(
    {
        "state",
        "numeric_state",
        "template",
        "zone",
        # UI-built motion/presence automations commonly land on
        # `platform: device` rather than `state` — same intent,
        # different YAML surface.
        "device",
    }
)


def _has_event_driven_trigger(triggers: list[Any]) -> bool:
    """Whether any trigger fires on an entity/event condition rather
    than a schedule."""
    for t in triggers:
        if isinstance(t, dict) and t.get("platform") in _EVENT_DRIVEN_PLATFORMS:
            return True
    return False


def _state_trigger_signatures(
    triggers: list[Any],
) -> set[tuple[str, str | None, int | None]]:
    """Extract (entity_id, to_state, for_seconds) signatures from state
    triggers.

    `to` is normalized to None when missing so triggers without a
    specific value (the "any change" form) match each other.

    v1.5.27: `for:` duration is now part of the signature. Two
    automations that trigger on `light.x → on` but with very
    different `for:` durations have materially different firing
    semantics — one fires immediately, the other fires N minutes
    after the state stays. Treating them as conflicts produced
    annoying false-positive duplicate flags. With for_seconds in
    the signature, only matched-or-both-missing `for:` count as
    conflicts.

    `for_seconds` is None when no `for:` is set (the "fire
    immediately" form). When both triggers omit `for:`, both sigs
    have None and match — preserves legacy behavior for the common
    case. When one has `for:` and the other doesn't, sigs differ —
    no match — no conflict flagged. That's the intended semantics
    refinement.
    """
    sigs: set[tuple[str, str | None, int | None]] = set()
    for t in triggers:
        if not isinstance(t, dict) or t.get("platform") != "state":
            continue
        eid = t.get("entity_id")
        to_val = t.get("to")
        for_seconds = _normalize_duration(t.get("for"))
        # entity_id can be a string or list of strings
        if isinstance(eid, str):
            entity_ids = [eid]
        elif isinstance(eid, list):
            entity_ids = [e for e in eid if isinstance(e, str)]
        else:
            continue
        # to: can be a string, list, or None ("any change")
        if isinstance(to_val, list):
            to_values: list[str | None] = [
                str(v) for v in to_val if isinstance(v, (str, int, bool))
            ]
        elif isinstance(to_val, str):
            to_values = [to_val]
        else:
            to_values = [None]
        for e in entity_ids:
            for v in to_values:
                sigs.add((e, v, for_seconds))
    return sigs


def _normalize_duration(value: Any) -> int | None:
    """Convert HA's varied `for:` formats into seconds.

    Accepts:
      - None / missing                  → None (no `for:` set)
      - int / float / numeric str       → integer seconds
      - "HH:MM:SS" or "MM:SS" or "SS"   → parsed seconds
      - {"hours": 1, "minutes": 30, …}  → summed seconds
      - anything else (template?)       → None (can't compare safely)

    Templates land on None because comparing templated durations
    requires runtime evaluation — out of scope for a static
    conflict scanner. Two automations with template `for:` won't
    falsely match by signature; they'll get the v1.5.27 "for is
    unknown, don't compare" treatment.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None  # filter booleans out before int check below
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        # Could be "300" (seconds), "5:00", "00:05:00", etc.
        try:
            return int(value)
        except ValueError:
            pass
        parts = value.split(":")
        try:
            if len(parts) == 3:
                h, m, s = (int(p) for p in parts)
                return h * 3600 + m * 60 + s
            if len(parts) == 2:
                m, s = (int(p) for p in parts)
                return m * 60 + s
        except ValueError:
            return None
        return None
    if isinstance(value, dict):
        try:
            return (
                int(value.get("hours", 0)) * 3600
                + int(value.get("minutes", 0)) * 60
                + int(value.get("seconds", 0))
            )
        except (TypeError, ValueError):
            return None
    return None


def _as_list(value: Any) -> list[Any]:
    """Triggers/actions can be a single dict or a list of dicts in HA YAML."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _times_close(t1: str | None, t2: str | None, threshold_min: int) -> bool:
    """Whether HH:MM[:SS] strings are within threshold_min minutes."""
    if not isinstance(t1, str) or not isinstance(t2, str):
        return False
    try:
        m1 = _to_minutes(t1)
        m2 = _to_minutes(t2)
    except (ValueError, IndexError):
        return False
    return abs(m1 - m2) <= threshold_min


def _to_minutes(t: str) -> int:
    parts = t.split(":")
    return int(parts[0]) * 60 + int(parts[1])


def _extract_service_targets(actions: Any) -> dict[str, set[str]]:
    """Map service name → target entity_ids across a list of actions.

    Used by the cross-trigger shadow branch, which needs intent
    (service) — not just target — to avoid flagging complementary
    automations ("turn_on at dusk" vs "turn_off at bedtime") as
    duplicates. Reads both the classic `service:` key and the
    2024.8+ `action:` key.
    """
    out: dict[str, set[str]] = {}
    for action in _as_list(actions):
        if not isinstance(action, dict):
            continue
        service = action.get("service") or action.get("action")
        if not isinstance(service, str):
            continue
        entities = _extract_target_entities([action])
        if entities:
            out.setdefault(service, set()).update(entities)
    return out


def _step_targets(step: dict[str, Any]) -> set[str]:
    """Entity_ids one action step acts on, not counting nested steps.

    Reads ``target.entity_id``, ``data.entity_id`` and the legacy
    top-level ``entity_id`` (not on a condition step: there it is what
    the step checks). Comma-separated strings are split.
    """
    entities: set[str] = set()

    def _add(value: Any) -> None:
        for item in _as_list(value):
            if isinstance(item, str):
                entities.update(p.strip() for p in item.split(",") if p.strip())

    target = step.get("target")
    if isinstance(target, dict):
        _add(target.get("entity_id"))
    data = step.get("data")
    if isinstance(data, dict):
        _add(data.get("entity_id"))
    if "condition" not in step:
        _add(step.get("entity_id"))
    return entities


def _targets_per_step(actions: Any) -> list[set[str]]:
    """``_step_targets`` for every step, nested ones included."""
    from ..lib.automation_keys import flatten_actions

    return [_step_targets(step) for step in flatten_actions(actions)]


def _extract_target_entities(actions: Any) -> set[str]:
    """Pull every entity_id the actions act on.

    Walks nested ``choose`` / ``default`` / ``if-then-else`` /
    ``sequence`` / ``parallel`` / ``repeat`` blocks (#131). Condition
    steps and ``wait_for_trigger`` only read entities, so they don't
    count.
    """
    entities: set[str] = set()
    for step_targets in _targets_per_step(actions):
        entities |= step_targets
    return entities
