"""Tests for lib/retired_coverage — retired patterns stay retired (#116)."""
from __future__ import annotations

from custom_components.ha_insights.lib.retired_coverage import (
    RetiredCoverage,
    build_retired_coverage,
    signature_key,
)


def _single(eid: str, **extra: object) -> dict:
    return {"kind": "stale_automation", "entity_id": eid, **extra}


def _cohort(rep: str, members: list[str], label: str) -> dict:
    return {
        **_single(rep),
        "_grouped_under": label,
        "_member_entities": sorted(members),
    }


def test_signature_ignores_entity_and_grouping_keys() -> None:
    assert signature_key(_single("automation.a")) == signature_key(
        _cohort("automation.b", ["automation.b", "automation.c"], "x")
    )


def test_signature_keeps_pattern_keys() -> None:
    assert signature_key({"kind": "k", "area_id": "kitchen"}) != signature_key(
        {"kind": "k", "area_id": "lounge"}
    )


def test_empty_coverage_covers_nothing() -> None:
    cov = RetiredCoverage()
    assert not cov.covers(
        insight_id="x", detector="d", fingerprint=_single("automation.a")
    )


def test_retired_id_is_covered() -> None:
    cov = build_retired_coverage([("id1", "stale_automation", _single("automation.a"))])
    assert cov.covers(insight_id="id1", detector="stale_automation", fingerprint={})


def test_verdict_only_id_is_covered() -> None:
    """Row deleted by the old sweep; verdict history still says retired."""
    cov = build_retired_coverage([], ["gone_id"])
    assert cov.covers(insight_id="gone_id", detector="d", fingerprint={})


def test_retired_cohort_covers_each_member_individually() -> None:
    cov = build_retired_coverage(
        [
            (
                "cohort_id",
                "stale_automation",
                _cohort("automation.a", ["automation.a", "automation.b"], "automation.* (cohort)"),
            )
        ]
    )
    for eid in ("automation.a", "automation.b"):
        assert cov.covers(
            insight_id=f"new_{eid}",
            detector="stale_automation",
            fingerprint=_single(eid),
        )


def test_new_member_not_covered_by_old_cohort() -> None:
    cov = build_retired_coverage(
        [("c", "stale_automation", _cohort("automation.a", ["automation.a"], "l"))]
    )
    assert not cov.covers(
        insight_id="n", detector="stale_automation", fingerprint=_single("automation.z")
    )


def test_other_detector_not_covered() -> None:
    cov = build_retired_coverage([("c", "stale_automation", _single("automation.a"))])
    assert not cov.covers(
        insight_id="n", detector="long_tail", fingerprint=_single("automation.a")
    )


def test_different_pattern_same_entity_not_covered() -> None:
    cov = build_retired_coverage(
        [("c", "location_proposal", {"kind": "lp", "entity_id": "sensor.t", "area_id": "a"})]
    )
    assert not cov.covers(
        insight_id="n",
        detector="location_proposal",
        fingerprint={"kind": "lp", "entity_id": "sensor.t", "area_id": "b"},
    )


def test_cohort_candidate_needs_all_members_covered() -> None:
    cov = build_retired_coverage(
        [("c", "d", _single("sensor.a"))]
    )
    fp = _cohort("sensor.a", ["sensor.a", "sensor.b"], "l")
    assert not cov.covers(insight_id="n", detector="d", fingerprint=fp)


def test_member_keys_of_cohort_expands_members() -> None:
    from custom_components.ha_insights.lib.retired_coverage import member_keys_of

    fp = _cohort("automation.a", ["automation.b", "automation.a"], "l")
    keys = member_keys_of("stale_automation", fp)
    assert sorted(k[2] for k in keys) == ["automation.a", "automation.b"]
    assert {k[0] for k in keys} == {"stale_automation"}
