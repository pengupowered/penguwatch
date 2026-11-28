"""Titles' details: network, ratings, artwork, alternative titles, from the catalogue chain.

`DetailsMixin` is part of `EnrichMixin` (sync/enrich.py), which supplies `catalog_for`, `pace`, the back-off helpers
and the repository. One write per enriched title (`repository.store_details`).
"""

import logging
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional

from penguwatch import clock
from penguwatch.catalog import anime_default
from penguwatch.db.shows import UpkeepTitle
from penguwatch.models import MediaType, Show, ShowStatus
from penguwatch.sync import backoff
from penguwatch.pace import JITTER_SPREAD, Pace, jitter
from penguwatch.neutral.titles import stored_ratings, title_names
from penguwatch.sync.titles import merge_title

logger = logging.getLogger("penguwatch.sync")

# How old a stored detail may get (hours, before the preset's scale and the per-title jitter), by kind of title
DETAILS_AGE_H = 14 * 24            # a title that may still change, and a completed anime (its sequels are read with it)
DETAILS_AGE_ENDED_H = 30 * 24      # an ended title that is not a completed anime
DETAILS_AGE_MOVIE_H = 90 * 24


def details_age_hours(pace: Pace, show) -> float:
    """How old a title's stored details may get: 14 days, 90 for a movie, 30 for a title that has ended (its ratings
    hardly move) except a completed anime (the details carry its sequels: a new season is announced for a finished
    one), all scaled by the preset and stretched by up to 20 % per title so titles stamped together do not fall
    due together."""
    if show.media_type == MediaType.MOVIE:
        base = DETAILS_AGE_MOVIE_H
    elif show.is_ended and not (show.media_type == MediaType.ANIME and show.status == ShowStatus.COMPLETED):
        base = DETAILS_AGE_ENDED_H
    else:
        base = DETAILS_AGE_H
    return pace.age(base) * (1 + JITTER_SPREAD * jitter(show.id))


class DetailsMixin:
    async def enrich_titles(self, show_ids: Optional[Iterable[int]] = None, limit: Optional[int] = None,
                            pace: bool = True) -> int:
        """Fills network / ratings / artwork from the catalogue's details for new or stale titles.

        Details are fetched one title at a time, a pause apart (the preset's); pass pace=False when a person is waiting
        on the result (accepting incoming changes). `limit` defaults to the preset's titles per pass."""
        if limit is None:
            limit = self.pace.details_per_pass
        background = show_ids is None
        attempts: Dict[str, str] = {}
        if not background:  # asked for by a person or an import: never subject to the failure back-off
            targets = [s for s in [await self.repository.get_show_by_id(i) for i in show_ids] if s]
            # Not yet read, or without a network (a movie never has one: asked again at most once a day, and only for
            # what can have one)
            targets = [s for s in targets if self.catalog_for(s) and (not s.enriched_at or (
                not s.network and s.media_type != MediaType.MOVIE and clock.older_than(s.enriched_at, timedelta(days=1))))]
        else:
            attempts = await self._load_attempts()
            targets = await self._background_targets(limit, attempts)
        targets = targets[:limit]
        if not targets:
            return 0

        async def run(s: Show) -> None:
            try:
                await self._enrich_one(s)
            except Exception as e:
                logger.debug(f"Enrichment of {s.title} failed: {e}")

        if background:
            async def enrich(target) -> bool:
                s = await self.repository.get_show_by_id(target.id)  # read whole only now (the targets are light)
                if s is None:
                    return True  # removed meanwhile
                ok = await self._enrich_one(s)
                if ok and s.released_on is None:
                    await self._note_undated(s, attempts)
                return ok

            await self._run_tracked(targets, "enrich", attempts, enrich, pace)
        else:
            await self._paced(targets, run, pace, self._pause())
        return len(targets)

    async def _note_undated(self, show: Show, attempts: Dict[str, str]) -> None:
        """Remembers (like a failed attempt, under "release:<id>") that the catalogue gave no release date for a
        title that has none, so the backfill does not ask again every cycle."""
        fresh = await self.repository.get_show_by_id(show.id)
        if fresh is not None and fresh.released_on is None:
            attempts.update(backoff.record(attempts, f"release:{show.id}", clock.utc_now()))

    async def _background_targets(self, limit: int, attempts: Dict[str, str]) -> List[UpkeepTitle]:
        """Titles due for details: those with no release date yet (titles not out yet and Plan to Watch first; a title
        the catalogue gave none for is asked again after a day, or a week when it looks released), then stale ones (see
        `details_age`), then those whose alternative titles were never fetched (titles being watched first, so Up Next fills
        soonest; anime before others), all subject to the back-off. Logs how many of the latter wait for a later
        cycle. Decided on light rows (repository.upkeep_titles), not parsed titles."""
        unchecked = await self.repository.get_unchecked_title_ids(self._catalog_providers())
        shows = [s for s in await self.repository.upkeep_titles(self._catalog_providers()) if self.catalog_for(s)]
        undated = sorted((s for s in shows if s.released_on is None),
                         key=lambda s: (s.is_released, s.status != ShowStatus.PLANTOWATCH, s.status != ShowStatus.WATCHING,
                                       s.media_type != MediaType.ANIME, s.id))
        now = clock.utc_now()
        undated = [s for s in undated
                   if backoff.due(attempts, f"release:{s.id}", now, 24 if not s.is_released else 24 * 7)]
        undated_ids = {s.id for s in undated}
        stale = [s for s in shows if s.id not in undated_ids
                 and clock.older_than(s.enriched_at, timedelta(hours=details_age_hours(self.pace, s)), now)]
        stale_ids = {s.id for s in stale}
        backfill = sorted((s for s in shows if s.id in unchecked and s.id not in stale_ids and s.id not in undated_ids),
                          key=lambda s: (s.status != ShowStatus.WATCHING, s.media_type != MediaType.ANIME))
        due = (self._not_backed_off(undated, "enrich", attempts) + self._not_backed_off(stale, "enrich", attempts)
               + self._not_backed_off(backfill, "enrich", attempts))
        waiting = len(unchecked) - sum(1 for s in due[:limit] if s.id in unchecked)
        if waiting > 0:
            logger.info(f"English/alternative title backfill: {waiting} titles still to fetch")
        return due

    async def _enrich_one(self, show: Show) -> bool:
        """Stamps and stores what the catalogue knows, in one write transaction (columns, ratings, other names); False
        when it returned nothing for the title."""
        fields: Dict[str, Any] = {"enriched_at": clock.iso(clock.utc_now())}
        title = await self._fetch_title(show)
        fields.update(merge_title(show, title))
        await self._match_service(show, fields)
        await self.repository.store_details(show.id, fields, await self._builtin_ratings(show, title),
                                            title_names(show, title))
        return title is not None

    async def store_ratings(self, show: Show, title) -> None:
        """Stores the details' built-in ratings that have no column on their own (a title just added by a person)."""
        for source, value in (await self._builtin_ratings(show, title)).items():
            try:
                await self.repository.set_title_ratings(source, {show.id: value}, events="none")
            except Exception as e:
                logger.debug(f"Rating {source} of {show.title} not stored: {e}")

    async def _builtin_ratings(self, show: Show, title) -> Dict[str, Any]:
        """The details' built-in ratings that have no column (they go to title_ratings, quietly: no rating event for a
        refresh). Only for a source whose row is built-in: a custom source with the same id is never written to."""
        ratings = stored_ratings(title) if title is not None else {}
        if not ratings:
            return {}
        builtin = await self.repository.builtin_rating_source_ids()
        for source in [s for s in ratings if s not in builtin]:
            # not set up (its driver is not in config.yaml's drivers:), or a custom source
            logger.debug(f"Rating {source} of {show.title} not stored: no built-in source of that id")
            del ratings[source]
        return ratings

    async def _fetch_title(self, show: Show):
        """The catalogue's details of the title, or None when the lookup fails."""
        catalog = self.catalog_for(show)
        if catalog is None:
            return None
        try:
            return await catalog.title(show.media_type.value, show.ids)
        except Exception as e:
            logger.debug(f"Details for {show.title} failed: {e}")
            return None

    async def _match_service(self, show: Show, fields: Dict[str, Any]) -> None:
        """Auto-matches the streaming service (unless set by hand) into `fields`."""
        if not show.service_manual and not show.service_id:
            network = fields.get("network") or show.network
            sid = await self.repository.match_service_by_network(network, title=show.title)
            if not sid and show.media_type == MediaType.ANIME:
                sid = await self.repository.default_anime_service()
                if sid:
                    fields.setdefault("network", network or anime_default().network)
            if sid:
                fields["service_id"] = sid
