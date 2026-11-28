"""The upcoming schedule: episodes the schedule providers (a calendar file, an airing list) say are coming.

`ScheduleMixin` is part of `EnrichMixin` (sync/enrich.py). `sync_upcoming_schedule` is a list of named steps; the two
decisions about an entry for a title with a stored episode list (`has_aired`, `list_agrees`) are pure functions.
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Set

from penguwatch import clock
from penguwatch.models import Show
from penguwatch.release import episode_aired, instant_stamp
from penguwatch.sync import flags

logger = logging.getLogger("penguwatch.sync")


def has_aired(stored, now_at: str, today: str) -> bool:
    """The stored episode (None: the list lacks it) has aired already: the schedule has nothing to add."""
    return stored is not None and episode_aired(stored.air_at, stored.air_date, now_at, today)


def list_agrees(stored, entry) -> bool:
    """The stored list already says what the schedule entry says: the same time, or for a day-only entry the same day
    (the list's time may fall on it)."""
    if stored is None:
        return False
    if entry.air_at:
        return stored.air_at == entry.air_at
    return (stored.air_date or "")[:10] == entry.air_date[:10]


def next_episode_changes(show: Show, entry, today: str) -> bool:
    """The entry is the title's next episode to air: today or later, and earlier than the one stored (or the stored
    one is already past)."""
    return entry.air_date >= today and (
        not show.next_episode_air_date or entry.air_date < show.next_episode_air_date
        or show.next_episode_air_date < today)


@dataclass
class ScheduleRun:
    """What one pass over the schedule collects and decides on."""
    now_at: str
    today: str
    seen: Dict[str, str]
    flagged: Set[int]
    known: Dict[str, Dict[Any, int]] = field(default_factory=dict)  # provider -> {id: show id}: the lists cover far more than the library
    stored: Dict[int, Dict[Any, Any]] = field(default_factory=dict)  # show id -> {(season, number): stored episode}
    touched: Set[int] = field(default_factory=set)
    retimed: Set[int] = field(default_factory=set)
    seen_before: Dict[str, str] = field(default_factory=dict)
    flagged_before: Set[int] = field(default_factory=set)

    def __post_init__(self):
        self.seen_before = dict(self.seen)
        self.flagged_before = set(self.flagged)


class ScheduleMixin:
    async def sync_upcoming_schedule(self) -> int:
        """Upcoming episodes from the schedule providers. A title without a full episode list gets them as its
        episodes. For a title with one, an entry that has a time only sets the time (`air_at`, and the day it falls on)
        of the matching stored episode, when that has not aired and its stored day is within two days of the entry's:
        the schedule is the sharper source (an episode list's time can be a few minutes off), and the guard stops a
        numbering mismatch from moving the wrong episode. An entry the stored list does not have, or one that puts a
        stored, not yet aired episode on another day, flags the title: its list is fetched at the next pass (once for
        each thing the schedule shows, so a numbering the list never agrees with is not asked for again and again)."""
        try:
            entries = []
            for schedule in self.schedules:
                entries.extend(await schedule.upcoming())
            run = ScheduleRun(now_at=instant_stamp(clock.utc_now()), today=clock.today().isoformat(),
                              seen=await flags.load_calendar_seen(self.repository),
                              flagged=await self._load_refetch())
            for entry in entries:
                await self._apply_entry(run, entry)
            await self._finish_schedule(run)
            return len(run.touched | run.retimed)
        except Exception as e:
            logger.warning(f"Error updating the upcoming schedule: {e}")
            return 0

    async def _show_for_entry(self, run: ScheduleRun, entry) -> Optional[Show]:
        """The library title the entry is for (its first id that the library knows), or None."""
        if not entry.ids:
            return None
        provider, ext = next(iter(entry.ids.items()))
        if provider not in run.known:
            run.known[provider] = await self.repository.get_external_ids(provider)
        if ext not in run.known[provider]:
            return None
        return await self.repository.get_show_by_id(run.known[provider][ext]) or None

    async def _apply_entry(self, run: ScheduleRun, entry) -> None:
        show = await self._show_for_entry(run, entry)
        if show is None:
            return
        if show.episodes_synced_at:  # the full episode list gives the dates; the schedule may sharpen the time
            await self._apply_to_listed(run, show, entry)
        else:
            await self._add_to_unlisted(run, show, entry)

    async def _apply_to_listed(self, run: ScheduleRun, show: Show, entry) -> None:
        """An entry for a title with a stored episode list: sharpen the time of the episode, or flag the title when the
        list lacks the entry or disagrees with it."""
        if show.id not in run.stored:
            run.stored[show.id] = {(x.season, x.number): x for x in await self.repository.get_episodes(show.id)}
        mine = run.stored[show.id].get((entry.season, entry.number))
        if has_aired(mine, run.now_at, run.today):
            return
        if entry.air_at and mine is not None and await self.repository.apply_scheduled_time(
                show.id, entry.season, entry.number, entry.air_date, entry.air_at):
            run.retimed.add(show.id)
            return
        if list_agrees(mine, entry) or self.catalog_for(show) is None:
            return
        signature = f"{entry.season}x{entry.number}@{entry.air_at or entry.air_date}"
        if run.seen.get(str(show.id)) != signature:  # once for each thing the schedule shows
            run.seen[str(show.id)] = signature
            run.flagged.add(show.id)

    async def _add_to_unlisted(self, run: ScheduleRun, show: Show, entry) -> None:
        """An entry for a title without a full list: it becomes an episode, and maybe the title's next one."""
        await self.repository.upsert_episode_list(
            show.id, [{"season": entry.season, "number": entry.number, "title": entry.title,
                       "air_date": entry.air_date, "air_at": entry.air_at}])
        run.touched.add(show.id)
        if next_episode_changes(show, entry, clock.today().isoformat()):
            await self.repository.update_show_fields(show.id, {
                "next_episode_air_date": entry.air_date, "next_episode_air_at": entry.air_at,
                "next_episode_season": entry.season,
                "next_episode_number": entry.number, "next_episode_title": entry.title,
            })

    async def _finish_schedule(self, run: ScheduleRun) -> None:
        """Recounts the retimed titles and stores what the pass changed: the flags, what was seen, when."""
        for show_id in run.retimed:  # counts and the next air time follow the new time
            await self.repository.recompute_progress_from_episodes(show_id)
        if run.flagged != run.flagged_before:
            await self._store_refetch(run.flagged)
        if run.seen != run.seen_before:
            await flags.store_calendar_seen(self.repository, run.seen)
        if self.schedules and all(getattr(sc, "calendar_driven", False) and getattr(sc, "complete", False)
                                  for sc in self.schedules):
            await self.repository.set_state(flags.STATE_CALENDAR_AT, clock.iso(clock.utc_now()))
        await self.repository.set_state("schedule_last_sync", clock.iso(clock.utc_now()))
