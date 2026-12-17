"""Remember recorder answers for "when did this entity go unavailable".

After a restart HA resets ``last_changed`` for hundreds of unavailable
entities, so the unavailable-device detector asks the recorder about all
of them. On a big install that query took ~60 s while HA was still busy
starting, longer than the 30 s detector budget, so the scan threw the
answer away and the next scan asked again, for up to 48 hours.

An answer stays right for as long as the entity's live state hasn't
changed: the cache is keyed on the entity's live ``last_changed``. The
detector thread keeps running after a timeout, so the timed-out scan
still fills the cache and the next scan is fast.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class CachedSince:
    live_last_changed: datetime
    since: datetime
    lower_bound: bool


class UnavailableSinceCache:
    """entity_id -> CachedSince, valid while live last_changed matches."""

    def __init__(self) -> None:
        self._entries: dict[str, CachedSince] = {}

    def split(
        self, suspects: dict[str, datetime]
    ) -> tuple[dict[str, datetime], set[str], list[str]]:
        """Split ``{entity_id: live last_changed}`` into cached answers
        and the entity ids that still need a recorder query.

        Returns ``(since, lower_bounds, to_query)``. Entries for entities
        that are no longer suspects are dropped, so the cache can't grow
        past the current suspect list.
        """
        for eid in list(self._entries):
            if eid not in suspects:
                del self._entries[eid]
        since: dict[str, datetime] = {}
        lower_bounds: set[str] = set()
        to_query: list[str] = []
        for eid, live in suspects.items():
            hit = self._entries.get(eid)
            if hit is None or hit.live_last_changed != live:
                to_query.append(eid)
                continue
            since[eid] = hit.since
            if hit.lower_bound:
                lower_bounds.add(eid)
        return since, lower_bounds, to_query

    def store(
        self,
        queried: dict[str, datetime],
        since: dict[str, datetime],
        lower_bounds: set[str],
    ) -> None:
        """Record the recorder's answers (``queried`` maps entity_id ->
        live last_changed). Only real answers are kept: an entity the
        recorder said nothing about (no history, its last row was a
        working state, or a failed batch) is asked again next scan."""
        for eid, live in queried.items():
            if eid not in since:
                continue
            self._entries[eid] = CachedSince(
                live_last_changed=live,
                since=since[eid],
                lower_bound=eid in lower_bounds,
            )

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)
