"""Metadata upkeep from the catalogue chain, as one mixin of `SyncEngine`.

`EnrichMixin` is the facade: it holds what the parts share (the pace, which catalogue knows a title, the paced and
back-off-tracked loop) and is composed of one mixin per job:

* sync/details.py       a title's details (network, ratings, artwork, alternative titles)
* sync/episode_lists.py which episode lists are due (a pure policy) and fetching them
* sync/schedule.py      the upcoming schedule
* sync/flags.py         the small app_state blobs those keep

It relies on `self.catalogs` (CatalogProviders, first that knows a title wins), `self.schedules`, `self.library` and
`self.repository`.
"""

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

from penguwatch import clock
from penguwatch.models import Show
from penguwatch.sync import backoff
from penguwatch.sync.details import DetailsMixin
from penguwatch.sync.episode_lists import EpisodeListsMixin
from penguwatch.sync.flags import STATE_CALENDAR_AT  # noqa: F401  (the calendar's read time; tests name it here)
from penguwatch.pace import Pace
from penguwatch.sync.schedule import ScheduleMixin

logger = logging.getLogger("penguwatch.sync")

# Normal's pause between consecutive catalogue requests of one background batch (read at call time, so tests can zero
# it); the other presets and the Advanced setting are laid over it (penguwatch/pace.py).
CALL_SPACING_S = 0.5


class EnrichMixin(DetailsMixin, EpisodeListsMixin, ScheduleMixin):
    @property
    def pace(self) -> Pace:
        """How aggressive the upkeep is: the library driver's live setting (LibrarySync.pace)."""
        return self.library.pace

    def _pause(self) -> float:
        return self.pace.pause_seconds(CALL_SPACING_S)

    def catalog_for(self, show: Show):
        """The catalogue that looks the title up: the library driver's own, when the title has its id and it is in the
        chain (its episode numbering is the one the library's pushes use), else the first catalogue the title has an id
        for (None: no catalogue knows it)."""
        own = self.library.key_provider
        if show.ids.get(own):
            for catalog in self.catalogs:
                if catalog.key_provider == own:
                    return catalog
        for catalog in self.catalogs:
            if show.ids.get(catalog.key_provider):
                return catalog
        return None

    def _catalog_providers(self) -> List[str]:
        return [c.key_provider for c in self.catalogs]

    async def _load_attempts(self) -> Dict[str, str]:
        return backoff.load(await self.repository.get_state(backoff.STATE_KEY))

    @staticmethod
    def _not_backed_off(shows: List[Show], kind: str, attempts: Dict[str, str]) -> List[Show]:
        now = clock.utc_now()
        return [s for s in shows if backoff.due(attempts, f"{kind}:{s.id}", now)]

    async def _run_tracked(self, targets: List[Show], kind: str, attempts: Dict[str, str],
                           work: Callable[[Show], Awaitable[bool]], pace: bool = True) -> None:
        """Runs `work` per title (paced); a False result or an exception starts a 24 h back-off for that
        title, success clears it. The attempts dict is written once, at the end, and only if it changed."""
        before = dict(attempts)

        async def one(s: Show) -> None:
            key = f"{kind}:{s.id}"
            try:
                ok = bool(await work(s))
            except Exception as e:
                logger.debug(f"{kind} refresh of {s.title} failed: {e}")
                ok = False
            if ok:
                attempts.pop(key, None)
            else:
                attempts.update(backoff.record(attempts, key, clock.utc_now()))

        try:
            await self._paced(targets, one, pace, self._pause())
        finally:
            pruned = backoff.prune(attempts, clock.utc_now())
            if pruned != before:
                if pruned:
                    await self.repository.set_state(backoff.STATE_KEY, backoff.dump(pruned))
                else:
                    await self.repository.delete_state(backoff.STATE_KEY)

    @staticmethod
    async def _paced(items: Iterable[Any], work: Callable[[Any], Awaitable[None]], pace: bool = True,
                     pause: Optional[float] = None) -> None:
        """Runs `work(item)` one item at a time, sleeping `pause` (default CALL_SPACING_S) between items (not after
        the last)."""
        for i, item in enumerate(items):
            if i and pace:
                await asyncio.sleep(CALL_SPACING_S if pause is None else pause)
            await work(item)
