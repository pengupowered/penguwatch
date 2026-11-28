"""Episode lists: which titles' lists are due (a pure policy), fetching one, and the on-demand `ensure_episode_list`.

`EpisodeListsMixin` is part of `EnrichMixin` (sync/enrich.py), which supplies `catalog_for`, `pace`, the back-off
helpers and the repository.
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from penguwatch import clock, telemetry
from penguwatch.db.shows import UpkeepTitle
from penguwatch.drivers.guard import TooLargeReply
from penguwatch.models import MediaType, Show, ShowStatus
from penguwatch.release import episode_aired, instant_stamp
from penguwatch.sync import flags
from penguwatch.pace import JITTER_SPREAD, Pace, jitter

logger = logging.getLogger("penguwatch.sync")

# How old a stored episode list may get (hours, before the preset's scale and the per-title jitter), by kind of title
LIST_AGE_WATCHING_H = 20
LIST_AGE_WATCHING_CALENDAR_H = 3 * 24   # the calendar files say when something changes: the poll is the fallback
LIST_AGE_WAITING_H = 3 * 24             # Plan to Watch and On Hold, not ended
LIST_AGE_WAITING_ENDED_H = 30 * 24      # the same, ended: nothing is coming
LIST_AGE_COMPLETED_H = 4 * 24           # completed and still running: watch for new seasons
CALENDAR_COVERS_H = 24                  # the calendar counts as covering the lists when it was read this recently
RECHECK_DUE_AFTER_H = 1                 # a watched show whose next episode just aired: fetched again after this long

REQUEST_DEADLINE_S = 3.0  # how long a request waits for a catalogue before it answers from what is stored
_REQUEST_DEADLINE = object()  # "the default deadline" (None means no deadline)
_LATE_REFRESHES: set = set()  # fetches that outlived their request; kept so they are not collected half-way
_BACKGROUND_LISTS: Dict[Any, Any] = {}  # (repository, show id) -> the background fetch of that title's list

_ORDER = {ShowStatus.WATCHING: 0, ShowStatus.PLANTOWATCH: 1, ShowStatus.HOLD: 1, ShowStatus.COMPLETED: 2}


def _late_refresh_done(task) -> None:
    _LATE_REFRESHES.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.debug(f"Late episode list refresh failed: {task.exception()}")


# --- the policy: no database, no network ---------------------------------------------------------------------------

def list_age(pace: Pace, show_id: int, hours: float) -> timedelta:
    """`hours` scaled by the preset and stretched by up to 20 % per title (so titles stamped together do not fall due
    together)."""
    return timedelta(hours=pace.age(hours) * (1 + JITTER_SPREAD * jitter(show_id)))


def next_episode_due(show: UpkeepTitle, now_at: str, today: str) -> bool:
    """The title's next episode's time has come (its moment, or its day when only that is known) while its stored list
    still says it is to come: its counts are recomputed from the stored list (no request), rather than when the list is
    next fetched (up to a day later), and a show being watched is fetched again too, in case the date moved. (The
    air-time waker, sync/airwaker.py, does the same recount at the minute, between syncs.)"""
    return bool(show.episodes_synced_at and (show.next_episode_air_at or show.next_episode_air_date)
                and episode_aired(show.next_episode_air_at, show.next_episode_air_date, now_at, today))


def list_is_due(show: UpkeepTitle, now: datetime, pace: Pace, covered: bool, due: bool) -> bool:
    """Whether the title's stored episode list is old enough to fetch again (a flagged title is not decided here).
    `covered`: the calendar was read lately; `due`: `next_episode_due`."""
    stamp = show.episodes_synced_at
    if show.status == ShowStatus.WATCHING:
        hours = LIST_AGE_WATCHING_CALENDAR_H if covered else LIST_AGE_WATCHING_H
        return (clock.older_than(stamp, list_age(pace, show.id, hours), now)
                or (due and clock.older_than(stamp, timedelta(hours=RECHECK_DUE_AFTER_H), now)))
    if show.status in (ShowStatus.PLANTOWATCH, ShowStatus.HOLD):
        return clock.older_than(stamp, list_age(
            pace, show.id, LIST_AGE_WAITING_ENDED_H if show.is_ended else LIST_AGE_WAITING_H), now)
    if show.status == ShowStatus.COMPLETED and not show.is_ended:  # still running: watch for new seasons
        return clock.older_than(stamp, list_age(pace, show.id, LIST_AGE_COMPLETED_H), now)
    return False


def priority(show: UpkeepTitle, flagged: Set[int]) -> tuple:
    """Flagged titles first, then what is being watched, then waiting titles, then completed ones."""
    return (show.id not in flagged, _ORDER.get(show.status, 3))


def lists_due(shows: Iterable[UpkeepTitle], now: datetime, today: str, pace: Pace, covered: bool, flagged: Set[int],
              can_fetch: Callable[[UpkeepTitle], bool] = lambda show: True) -> List[UpkeepTitle]:
    """The titles whose episode list is due, most wanted first. A watched show's list every 20 hours (3 days while
    the calendar covers it: it flags a title when something new or moved shows there), Plan to Watch and On Hold every
    3 days (30 for an ended title: nothing is coming), a completed title that is still running every 4 days, and any
    title the calendar flagged. Movies have no list; `can_fetch` says whether a catalogue knows the title."""
    now_at = instant_stamp(now)
    due = []
    for show in shows:
        if show.media_type == MediaType.MOVIE or not can_fetch(show):
            continue
        if show.id in flagged or list_is_due(show, now, pace, covered, next_episode_due(show, now_at, today)):
            due.append(show)
    due.sort(key=lambda s: priority(s, flagged))
    return due


class EpisodeListsMixin:
    async def _refresh_show_episodes(self, show: Show) -> bool:
        catalog = self.catalog_for(show)
        if catalog is None:
            return False
        try:
            episodes = await catalog.episodes(show.media_type.value, show.ids) or []
        except Exception as e:
            if isinstance(e, TooLargeReply):  # the stored list stays; the System tab and the checklist say why
                telemetry.annotate_too_large(e.key, show_id=show.id, title=show.title)
                await self._set_refusal(show.id, e.limit_bytes)
            raise
        await self._set_refusal(show.id, None)  # it answered within the limit
        eps = [{"show_id": show.id, "ids": e.ids, "season": e.season, "number": e.number, "title": e.title,
                "air_date": e.air_date, "air_at": e.air_at} for e in episodes]
        if not eps:
            return False
        await self.repository.upsert_episode_list(show.id, eps)
        # A title with a count but no watched episode (libraries made by older versions, a title added without a
        # list, a count-only pull such as a title marked completed in bulk): the list seeds per-episode flags in
        # airing order, from the count as it is NOW (`show` is as it was when the fetch began): a refresh that started
        # before a click must not undo the click (an unwatch of everything has already set the count to 0)
        current = await self.repository.get_show_by_id(show.id)
        if current is not None and current.watched_episodes > 0:
            existing = await self.repository.get_episodes(show.id)
            if not any(e.is_watched for e in existing):
                ordered = [e for e in existing if e.season > 0]
                await self.repository.set_episodes_watched(
                    show.id, [(e.season, e.number) for e in ordered[: current.watched_episodes]], True,
                    watched_at=current.last_watched_at)
        await self.repository.update_show_fields(show.id, {"episodes_synced_at": clock.iso(clock.utc_now())})
        await self.repository.recompute_progress_from_episodes(show.id)
        await self._unflag_refetch(show.id)
        return True

    async def _too_large_recently(self, show: Show) -> bool:
        record = await self.episode_refusal(show.id)
        return bool(record and 0 <= time.time() - record.get("at", 0) < 86400 and not self._limit_raised(show, record))

    async def ensure_episode_list(self, show: Show, max_age: timedelta = timedelta(hours=12),
                                  deadline: Any = _REQUEST_DEADLINE, force: bool = False,
                                  stored_will_do: bool = False) -> bool:
        """Makes sure we know the show's real episode list (needed to push exact season/episode).

        A person is waiting for this (a click, the episode checklist), so the catalogue gets `deadline` seconds
        (REQUEST_DEADLINE_S; None waits for it, as background callers may). When it is slower the stored list is used
        and the fetch carries on in the background, so the next look has it. `stored_will_do` (a click on progress,
        an episode or a season): a stored list that is merely older than `max_age` is used at once and fetched again in
        the background; only a title with no list waits for the catalogue."""
        if show.media_type == MediaType.MOVIE or not self.catalog_for(show):
            return False
        if show.episodes_synced_at and not clock.older_than(show.episodes_synced_at, max_age):
            return True
        if not force and await self._too_large_recently(show):
            return bool(show.episodes_synced_at)  # it was refused a short while ago, under this very limit
        if stored_will_do and show.episodes_synced_at:
            self._refresh_in_background(show)
            return True
        if deadline is _REQUEST_DEADLINE:
            deadline = REQUEST_DEADLINE_S
        try:
            if deadline is None:
                return await self._refresh_show_episodes(show)
            task = asyncio.ensure_future(self._refresh_show_episodes(show))
            done, _ = await asyncio.wait({task}, timeout=deadline)
            if not done:
                logger.debug(f"Episode list for {show.title} is slow; using the stored one while it loads.")
                _LATE_REFRESHES.add(task)
                task.add_done_callback(_late_refresh_done)
                return bool(show.episodes_synced_at)
            return task.result()
        except Exception as e:
            logger.debug(f"Episode list refresh failed for {show.title}: {e}")
            return bool(show.episodes_synced_at)

    def _refresh_in_background(self, show: Show) -> None:
        """Fetches the title's episode list without anyone waiting (at most one fetch per title at a time)."""
        key = (id(self.repository), show.id)
        if key in _BACKGROUND_LISTS:
            return
        task = asyncio.ensure_future(self._refresh_show_episodes(show))
        _BACKGROUND_LISTS[key] = task
        _LATE_REFRESHES.add(task)

        def done(t) -> None:
            _BACKGROUND_LISTS.pop(key, None)
            _late_refresh_done(t)

        task.add_done_callback(done)

    async def calendar_covers(self) -> bool:
        """Whether a schedule that sees every airing title (a calendar file) was read within the last day."""
        return not clock.older_than(await self.repository.get_state(flags.STATE_CALENDAR_AT), timedelta(hours=CALENDAR_COVERS_H))

    async def refresh_episode_lists(self, limit: Optional[int] = None) -> int:
        """Fetches the episode lists that are due (`lists_due`), up to the preset's titles per pass."""
        if limit is None:
            limit = self.pace.lists_per_pass
        shows = await self.repository.upkeep_titles(self._catalog_providers())  # light rows; whole titles only to fetch
        now, today = clock.utc_now(), clock.today().isoformat()
        await self._recount_aired(shows, now, today)
        covered = await self.calendar_covers()
        flagged = await self._load_refetch()
        targets = lists_due(shows, now, today, self.pace, covered, flagged, can_fetch=self.catalog_for)
        attempts = await self._load_attempts()
        targets = await self._not_waiting(targets, flagged, attempts)

        async def refresh(target) -> bool:
            show = await self.repository.get_show_by_id(target.id)
            return True if show is None else await self._refresh_show_episodes(show)  # None: removed meanwhile

        await self._run_tracked(targets[:limit], "episodes", attempts, refresh)
        return len(targets[:limit])

    async def _recount_aired(self, shows: Iterable[UpkeepTitle], now: datetime, today: str) -> None:
        """Counts a title's next episode as aired from the stored list once its time has come (`next_episode_due`)."""
        now_at = instant_stamp(now)
        for s in shows:
            if s.media_type != MediaType.MOVIE and next_episode_due(s, now_at, today):
                await self.repository.recompute_progress_from_episodes(s.id)

    async def _not_waiting(self, targets: List[UpkeepTitle], flagged: Set[int],
                           attempts: Dict[str, str]) -> List[UpkeepTitle]:
        """The due titles that are not backing off: a list refused as too large is asked for again at once once its
        limit was raised (not after 24 h)."""
        refusals = await self._load_refusals()
        raised = [s for s in targets if self._limit_raised(s, refusals.get(str(s.id)))]
        due = self._not_backed_off([s for s in targets if s not in raised], "episodes", attempts)
        return sorted(raised + due, key=lambda s: priority(s, flagged))

    # The state blobs live in sync/flags.py; these keep the engine's names for them.
    async def _load_refetch(self) -> set:
        return await flags.load_refetch(self.repository)

    async def _store_refetch(self, ids: set) -> None:
        await flags.store_refetch(self.repository, ids)

    async def _unflag_refetch(self, show_id: int) -> None:
        await flags.unflag_refetch(self.repository, show_id)

    async def _load_refusals(self) -> Dict[str, Dict[str, Any]]:
        return await flags.load_refusals(self.repository)

    async def episode_refusal(self, show_id: int) -> Optional[Dict[str, Any]]:
        return await flags.refusal_of(self.repository, show_id)

    async def _set_refusal(self, show_id: int, limit_bytes: Optional[int]) -> None:
        await flags.set_refusal(self.repository, show_id, limit_bytes)

    def _limit_raised(self, show: Show, record: Optional[Dict[str, Any]]) -> bool:
        """True when the title's episode list was refused as too large under a limit that is now different."""
        catalog = self.catalog_for(show)
        current = getattr(catalog, "episode_limit_bytes", None)
        return bool(record and current and record.get("limit_bytes") != current())
