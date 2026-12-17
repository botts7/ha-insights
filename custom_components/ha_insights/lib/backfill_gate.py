"""Keep scans from running on a half-filled buffer after a restart.

Setup starts a background backfill that reloads ~30 days of recorder
history into the event buffer (about a minute on a large install). A scan
started before it finishes sees only the few events captured since
startup: detectors emit little, and the stale-insight sweep then retires
everything they didn't re-emit (37 insights in one field run) and the
scan pushes notifications based on almost no data.

User-started scans wait for the backfill. The sweep is skipped whenever a
backfill is still running, whoever started the scan.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)

# Long enough for a big install's initial backfill; a stuck backfill must
# not block a user's scan forever.
BACKFILL_WAIT_TIMEOUT_SEC = 300.0


def backfill_running(entry_data: Any) -> bool:
    """True while this entry's backfill (initial or manual) is running."""
    if not isinstance(entry_data, dict):
        return False
    if entry_data.get("backfill_running"):
        return True
    task = entry_data.get("backfill_task")
    return task is not None and not task.done()


async def wait_for_backfill(
    entry_data: Any, max_wait_sec: float = BACKFILL_WAIT_TIMEOUT_SEC
) -> bool:
    """Wait for a running initial backfill. Returns True if it waited.

    Never raises: a failed, cancelled or slow backfill just ends the wait
    (the sweep guard in run_all_detectors still protects insights).
    """
    if not isinstance(entry_data, dict):
        return False
    task = entry_data.get("backfill_task")
    if task is None or task.done():
        return False
    _LOGGER.info("HA Insights scan: waiting for the history backfill to finish")
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=max_wait_sec)
    except (Exception, asyncio.CancelledError):
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise  # our own caller was cancelled, not the backfill
        _LOGGER.debug("HA Insights scan: stopped waiting for backfill", exc_info=True)
    return True
