"""The air-time waker: an episode counts as aired at the minute it airs, not at the next sync.

One task sleeps until the soonest moment any title's next episode airs (never more than CAP_S, so a date that moved
is noticed), then recounts the titles that came due from their stored episode lists (no network), and sleeps again. A
committed write that recomputed a title's counts, or retimed an episode, wakes it early (repository.air_changed) so
it looks at the next air times again; so do the start-up and every sync. Up Next and the library read stored counts,
so they are right within a few seconds of the air time.
"""

import asyncio
import logging
from datetime import datetime
from typing import Optional

from penguwatch import clock

logger = logging.getLogger("penguwatch")

CAP_S = 6 * 3600.0   # the longest sleep
MARGIN_S = 1.0       # past the air time: instants compare to the second, the wake must land after it
MIN_SLEEP_S = 1.0    # never spin
ERROR_WAIT_S = 60.0


def wait_seconds(next_moment: Optional[datetime], now: datetime, cap: float = CAP_S) -> float:
    """How long to sleep: until `next_moment` plus a margin, at most `cap`, at least MIN_SLEEP_S."""
    if next_moment is None:
        return cap
    return min(cap, max(MIN_SLEEP_S, (next_moment - now).total_seconds() + MARGIN_S))


async def air_wake_step(repo, cap: float = CAP_S) -> float:
    """One pass: recount the titles that have come due, then say how long to sleep. Returns the seconds."""
    due = await repo.recompute_due_shows()
    if due:
        logger.info(f"{len(due)} title(s) have a new episode out: counts updated.")
    return wait_seconds(await repo.next_air_moment(), clock.utc_now(), cap)


async def air_waker(repo, cap: float = CAP_S) -> None:
    """The background loop (a task of the sync worker's component); ends when cancelled at shutdown."""
    while True:
        try:
            repo.air_changed.clear()
            wait = await air_wake_step(repo, cap)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # never stops the loop
            logger.error(f"Error in the air-time waker: {e}", exc_info=True)
            wait = ERROR_WAIT_S
        try:
            await asyncio.wait_for(repo.air_changed.wait(), timeout=wait)
        except asyncio.TimeoutError:
            pass
