"""Retired-pattern coverage: "the user already said never show me this".

Retiring an insight is a permanent "don't auto-suggest" decision
(v1.5.46). Two things used to undo it (issue #116):

1. Cohort ids are unstable. `_dedup_grouped_insights` builds a merged
   insight's id from the representative's fingerprint plus the sorted
   member list. When one member drops out or a new one joins (a sensor
   goes unavailable, a new stale automation appears), the cohort gets a
   brand-new id and the retirement no longer matches.
2. The end-of-scan sweep deleted retired rows that weren't re-emitted,
   so the next emission inserted a fresh, un-retired row.

This module answers "is this freshly emitted insight already covered by
a retirement?" at the PER-MEMBER level, before cohort merging runs:

- A retired single-entity insight covers its own
  `(detector, signature, entity_id)`.
- A retired cohort covers `(detector, signature, member)` for every
  member it held when it was retired.
- Any insight whose id is retired (on the row, or per the verdict
  history for rows the old sweep already deleted) is covered.

`signature` is the fingerprint minus the per-entity and grouping keys,
so the same pattern on the same entity matches no matter which cohort
it was rolled into.

Zero HA imports. Pure functions on fingerprint dicts.
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

# Fingerprint keys that identify WHICH entity / cohort, not WHAT pattern.
_NON_SIGNATURE_KEYS: frozenset[str] = frozenset(
    {"entity_id", "_grouped_under", "_member_entities"}
)


def signature_key(fingerprint: Mapping[str, Any]) -> str:
    """Stable string for the pattern part of a fingerprint."""
    sig = {k: v for k, v in fingerprint.items() if k not in _NON_SIGNATURE_KEYS}
    return json.dumps(sig, sort_keys=True, default=str)


def entities_of(fingerprint: Mapping[str, Any]) -> list[str]:
    """Entities an insight is about: cohort members, else its entity_id."""
    members = fingerprint.get("_member_entities")
    if isinstance(members, (list, tuple)):
        return [m for m in members if isinstance(m, str)]
    eid = fingerprint.get("entity_id")
    return [eid] if isinstance(eid, str) else []


def member_keys_of(
    detector: str, fingerprint: Mapping[str, Any]
) -> list[tuple[str, str, str]]:
    """Per-entity `(detector, signature, entity_id)` keys for one insight.
    Used to persist user marks that must survive cohort id changes."""
    sig = signature_key(fingerprint)
    return [(detector, sig, eid) for eid in entities_of(fingerprint)]


@dataclass(frozen=True)
class PatternCoverage:
    """Per-scan lookup of patterns the user has acted on (retired, or
    marked as already automated). `covers` is True when the insight id
    is listed, or every entity it's about is covered for the same
    detector + signature."""

    ids: frozenset[str] = frozenset()
    member_keys: frozenset[tuple[str, str, str]] = field(default_factory=frozenset)

    def covers(
        self, *, insight_id: str, detector: str, fingerprint: Mapping[str, Any]
    ) -> bool:
        if insight_id in self.ids:
            return True
        entities = entities_of(fingerprint)
        if not entities:
            return False
        sig = signature_key(fingerprint)
        return all((detector, sig, eid) in self.member_keys for eid in entities)


def build_retired_coverage(
    retired_rows: Iterable[tuple[str, str, Mapping[str, Any]]],
    verdict_retired_ids: Iterable[str] = (),
) -> PatternCoverage:
    """Build coverage from `(insight_id, detector, fingerprint)` rows that
    have `retired_at` set, plus ids whose latest retire/unretire verdict
    is "retired" (restores retirements the pre-#116 sweep deleted)."""
    ids: set[str] = set(verdict_retired_ids)
    keys: set[tuple[str, str, str]] = set()
    for insight_id, detector, fingerprint in retired_rows:
        ids.add(insight_id)
        keys.update(member_keys_of(detector, fingerprint))
    return PatternCoverage(ids=frozenset(ids), member_keys=frozenset(keys))


# Original name from v1.24.2; kept so existing imports keep working.
RetiredCoverage = PatternCoverage
