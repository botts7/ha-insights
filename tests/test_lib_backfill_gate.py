"""lib/backfill_gate: scans wait for the post-restart backfill."""
from __future__ import annotations

import asyncio

import pytest

from custom_components.ha_insights.lib.backfill_gate import (
    backfill_running,
    wait_for_backfill,
)


@pytest.mark.asyncio
async def test_waits_for_running_backfill() -> None:
    done = asyncio.Event()

    async def _backfill() -> None:
        await asyncio.sleep(0.05)
        done.set()

    data = {"backfill_task": asyncio.create_task(_backfill())}
    assert backfill_running(data)
    assert await wait_for_backfill(data) is True
    assert done.is_set()
    assert not backfill_running(data)
    assert await wait_for_backfill(data) is False


@pytest.mark.asyncio
async def test_failed_slow_or_cancelled_backfill_never_raises() -> None:
    async def _boom() -> None:
        raise RuntimeError("recorder gone")

    failed = asyncio.create_task(_boom())
    await asyncio.sleep(0)
    assert await wait_for_backfill({"backfill_task": failed}) is False  # already done
    # Read the exception so HA's test plugin doesn't flag it as unretrieved.
    assert isinstance(failed.exception(), RuntimeError)

    slow = asyncio.create_task(asyncio.sleep(10))
    assert await wait_for_backfill({"backfill_task": slow}, max_wait_sec=0.01) is True
    assert not slow.done()  # shielded: the backfill itself keeps going
    slow.cancel()

    cancelled = asyncio.create_task(asyncio.sleep(10))
    asyncio.get_running_loop().call_later(0.01, cancelled.cancel)
    assert await wait_for_backfill({"backfill_task": cancelled}) is True


def test_running_flag_and_junk() -> None:
    assert backfill_running({"backfill_running": True})
    assert not backfill_running({})
    assert not backfill_running(None)
