"""Episode queries for the repository."""

import json
from datetime import date, datetime, time
from typing import List, Optional, Dict, Any, Iterable, Tuple

from penguwatch import clock
from penguwatch.neutral.episodes import format_episode_code
from penguwatch.models import Show, Episode, MediaType, ShowStatus
from penguwatch.db._common import _utcnow
from penguwatch.db.shows import title_ref_tx
from penguwatch.drivers.base import normal_ids
from penguwatch.release import aired_sql_next, episode_aired, instant_stamp, utc_instant

# The airing list may move an episode's time by this many days at most (a guard against numbering mismatches), and an
# episode-list fetch that agrees with the airing list's day within it does not undo the list's time.
SCHEDULE_DAY_GUARD = 2


def _ids_json(ids: Optional[Dict[str, Any]]) -> Optional[str]:
    """An episode's provider ids as stored (None when there are none, so a stored set is kept)."""
    clean = normal_ids(ids)
    return json.dumps(clean, sort_keys=True) if clean else None


def _ids_from_json(raw: Optional[str]) -> Dict[str, Any]:
    try:
        value = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return normal_ids(value) if isinstance(value, dict) else {}


class EpisodesMixin:

    async def upsert_episode_list(self, show_id: int, episodes: List[Dict[str, Any]]) -> None:
        """Stores a show's full episode list (titles, air dates and moments), keeping existing watched flags.

        An episode whose time the airing list set (air_src 'schedule') and that has not aired keeps that time and its
        date when the list's date is within SCHEDULE_DAY_GUARD days of it: the list gives the same episode a coarser or
        older time, the airing list is the sharper one. A list that moves the episode further is
        believed (the airing list will say so too at its next sync, and then wins again)."""
        if not episodes:
            return
        now = instant_stamp(clock.utc_now())
        keep = ("episodes.air_src = 'schedule' AND episodes.air_at IS NOT NULL AND episodes.air_at > ? "
                "AND excluded.air_date IS NOT NULL AND episodes.air_date IS NOT NULL "
                f"AND abs(julianday(excluded.air_date) - julianday(episodes.air_date)) <= {SCHEDULE_DAY_GUARD}")
        async with self.write() as db:
            await db.executemany(
                f"""
                INSERT INTO episodes (show_id, ids_json, season, number, title, air_date, air_at, is_watched)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                ON CONFLICT(show_id, season, number) DO UPDATE SET
                    title = COALESCE(excluded.title, episodes.title),
                    air_date = CASE WHEN {keep} THEN episodes.air_date ELSE COALESCE(excluded.air_date, episodes.air_date) END,
                    air_at = CASE WHEN {keep} THEN episodes.air_at WHEN excluded.air_date IS NULL THEN episodes.air_at
                                  ELSE excluded.air_at END,
                    air_src = CASE WHEN {keep} THEN episodes.air_src WHEN excluded.air_date IS NULL THEN episodes.air_src
                                   ELSE NULL END,
                    ids_json = CASE WHEN excluded.ids_json IS NULL THEN episodes.ids_json
                                    ELSE json_patch(COALESCE(episodes.ids_json, '{{}}'), excluded.ids_json) END
                """,
                [
                    (show_id, _ids_json(ep.get("ids")), ep["season"], ep["number"], ep.get("title"),
                     ep.get("air_date"), ep.get("air_at"), now, now, now)
                    for ep in episodes
                ],
            )

    # Kept for compatibility: the upcoming-schedule sync uses the same upsert.
    async def upsert_upcoming_episodes(self, episodes: List[Dict[str, Any]]):
        by_show: Dict[int, List[Dict[str, Any]]] = {}
        for ep in episodes:
            by_show.setdefault(ep["show_id"], []).append(ep)
        for show_id, eps in by_show.items():
            await self.upsert_episode_list(show_id, eps)

    @staticmethod
    def _row_to_episode(r) -> Episode:
        return Episode(
            id=r["id"],
            show_id=r["show_id"],
            ids=_ids_from_json(r["ids_json"]),
            season=r["season"],
            number=r["number"],
            title=r["title"],
            air_date=r["air_date"],
            air_at=r["air_at"],
            is_watched=bool(r["is_watched"]),
            watched_at=r["watched_at"],
        )

    async def get_episodes(self, show_id: int) -> List[Episode]:
        db = await self.read_connection()
        return await self._episodes_tx(db, show_id)

    async def _episodes_tx(self, db, show_id: int) -> List[Episode]:
        """get_episodes on any connection (the write transaction's, to see what it has written)."""
        cursor = await db.execute(
            "SELECT * FROM episodes WHERE show_id = ? ORDER BY season ASC, number ASC", (show_id,)
        )
        return [self._row_to_episode(r) for r in await cursor.fetchall()]

    async def get_episodes_by_show(self, status: ShowStatus) -> Dict[int, List[Episode]]:
        """Every episode of the shows with this status in one query (instead of one query per show)."""
        db = await self.read_connection()
        cursor = await db.execute(
            "SELECT e.* FROM episodes e JOIN shows s ON e.show_id = s.id WHERE s.status = ? "
            "ORDER BY e.show_id ASC, e.season ASC, e.number ASC",
            (status.value,),
        )
        grouped: Dict[int, List[Episode]] = {}
        for r in await cursor.fetchall():
            grouped.setdefault(r["show_id"], []).append(self._row_to_episode(r))
        return grouped

    async def set_episodes_watched(
        self,
        show_id: int,
        keys: Iterable[Tuple[int, int]],
        watched: bool,
        watched_at: Optional[str] = None,
    ) -> int:
        """Marks (season, number) pairs watched/unwatched, creating placeholder rows if needed."""
        keys = list(keys)
        if not keys:
            return 0
        ts = (watched_at or _utcnow()) if watched else None
        async with self.write() as db:
            newly = []
            if watched and self._event_listeners:
                done = {(r["season"], r["number"]) for r in await (await db.execute(
                    "SELECT season, number FROM episodes WHERE show_id = ? AND is_watched = 1", (show_id,))).fetchall()}
                newly = [k for k in keys if k not in done]
            await db.executemany(
                """
                INSERT INTO episodes (show_id, season, number, is_watched, watched_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(show_id, season, number) DO UPDATE SET
                    is_watched = excluded.is_watched,
                    watched_at = CASE WHEN excluded.is_watched = 1 THEN COALESCE(episodes.watched_at, excluded.watched_at) ELSE NULL END
                """,
                [(show_id, s, n, 1 if watched else 0, ts) for s, n in keys],
            )
            if newly:
                ref = await title_ref_tx(db, show_id)
                if ref is not None:
                    self.queue_event("episode.watched", {
                        "title": ref, "watched_at": ts,
                        "episodes": [{"season": s, "number": n, "code": format_episode_code(s, n)} for s, n in sorted(newly)[:100]],
                        "count": len(newly)})
        return len(keys)

    async def replace_watched_episodes(
        self, show_id: int, watched: List[Tuple[int, int, Optional[str]]]
    ) -> None:
        """Makes the local watched set exactly match the library's list for this show."""
        async with self.write() as db:
            await self._replace_watched_episodes_tx(db, show_id, watched)

    async def _replace_watched_episodes_tx(
        self, db, show_id: int, watched: List[Tuple[int, int, Optional[str]]]
    ) -> None:
        await db.execute("UPDATE episodes SET is_watched = 0, watched_at = NULL WHERE show_id = ?", (show_id,))
        if watched:
            await db.executemany(
                """
                INSERT INTO episodes (show_id, season, number, is_watched, watched_at)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(show_id, season, number) DO UPDATE SET is_watched = 1, watched_at = excluded.watched_at
                """,
                [(show_id, s, n, at) for s, n, at in watched],
            )

    async def recompute_progress_from_episodes(self, show_id: int) -> Optional[Show]:
        """Derives counts, 'up next' and next air date from the stored episode list.

        Only applies once the full episode list has been fetched (episodes_synced_at set);
        until then the counters the library reported are kept.
        """
        async with self.write() as db:
            await self._recompute_progress_tx(db, show_id)
        return await self.get_show_by_id(show_id)

    async def _recompute_progress_tx(self, db, show_id: int) -> None:
        """recompute_progress_from_episodes inside an open write transaction."""
        show = await self._show_by_id_tx(db, show_id)
        if not show or not show.episodes_synced_at or show.media_type == MediaType.MOVIE:
            return
        episodes = [e for e in await self._episodes_tx(db, show_id) if e.season > 0]
        if not episodes:
            return
        now_at, today = instant_stamp(clock.utc_now()), clock.today().isoformat()

        def has_aired(e: Episode) -> bool:
            return episode_aired(e.air_at, e.air_date, now_at, today)

        aired = [e for e in episodes if has_aired(e) or e.is_watched]
        watched = [e for e in episodes if e.is_watched]
        unwatched_aired = [e for e in aired if not e.is_watched]
        # the first episode that has not aired: by day, then by moment (an episode with only a day comes first in it)
        future = sorted((e for e in episodes if (e.air_date or e.air_at) and not has_aired(e)),
                        key=lambda e: ((e.air_date or e.air_at or "")[:10], e.air_at or "", e.season, e.number))
        last = max(watched, key=lambda e: (e.season, e.number)) if watched else None
        # Up next = first unwatched aired episode after the last watched one (falls back to earliest gap)
        nxt = None
        if last:
            after = [e for e in unwatched_aired if (e.season, e.number) > (last.season, last.number)]
            nxt = after[0] if after else None
        if nxt is None and unwatched_aired:
            nxt = unwatched_aired[0]

        fields: Dict[str, Any] = {
            "watched_episodes": len(watched),
            "aired_episodes": len(aired),
            "total_episodes": max(len(episodes), show.total_episodes if show.is_ended else 0),
            "last_watched": format_episode_code(last.season, last.number) if last else None,
            "next_to_watch": format_episode_code(nxt.season, nxt.number) if nxt else None,
            "next_episode_air_date": (future[0].air_date or "")[:10] or None if future else None,
            "next_episode_air_at": future[0].air_at if future else None,
            "next_episode_season": future[0].season if future else None,
            "next_episode_number": future[0].number if future else None,
            "next_episode_title": future[0].title if future else None,
        }
        await self._update_show_fields_tx(db, show_id, fields)

        self._air_dirty = True  # after the commit, the air-time waker (sync/airwaker.py) looks at the next air times again

    async def apply_scheduled_time(self, show_id: int, season: int, number: int, air_date: str, air_at: str) -> bool:
        """The airing list's time for an episode of a title that has a full episode list: sets `air_at` and `air_date`
        of the stored episode (and marks the time as the schedule's) when it has not aired, and its stored day is
        within SCHEDULE_DAY_GUARD days of `air_date`. Returns whether the episode changed. The caller recomputes the
        title's counts."""
        now_at, today = instant_stamp(clock.utc_now()), clock.today().isoformat()
        async with self.write() as db:
            cursor = await db.execute(
                "SELECT air_date, air_at, air_src FROM episodes WHERE show_id = ? AND season = ? AND number = ?",
                (show_id, season, number))
            row = await cursor.fetchone()
            if row is None or not row["air_date"]:
                return False
            if episode_aired(row["air_at"], row["air_date"], now_at, today):
                return False
            if not utc_instant(air_at) or abs((date.fromisoformat(air_date[:10])
                                                 - date.fromisoformat(row["air_date"][:10])).days) > SCHEDULE_DAY_GUARD:
                return False
            if row["air_at"] == air_at and row["air_date"] == air_date and row["air_src"] == "schedule":
                return False
            await db.execute(
                "UPDATE episodes SET air_at = ?, air_date = ?, air_src = 'schedule' "
                "WHERE show_id = ? AND season = ? AND number = ?", (air_at, air_date, show_id, season, number))
            self._air_dirty = True
            return True

    async def recompute_due_shows(self) -> List[int]:
        """Recounts, from the stored episode lists (no network), the titles whose next episode has come due: its
        moment has passed, or (only a day known) the day has come. Returns their ids."""
        now_at, today = instant_stamp(clock.utc_now()), clock.today().isoformat()
        db = await self.read_connection()
        cursor = await db.execute(
            "SELECT id FROM shows WHERE episodes_synced_at IS NOT NULL AND COALESCE(media_type, 'show') != 'movie' "
            f"AND {aired_sql_next('')}",
            (now_at, today))
        ids = [r[0] for r in await cursor.fetchall()]
        for show_id in ids:
            await self.recompute_progress_from_episodes(show_id)
        return ids

    async def next_air_moment(self) -> Optional[datetime]:
        """The soonest moment after now at which a title's next episode airs (its instant, or the start of its day
        in the household's zone when only the day is known); None when nothing is scheduled."""
        now_at, today = instant_stamp(clock.utc_now()), clock.today().isoformat()
        db = await self.read_connection()
        row = await (await db.execute(
            "SELECT (SELECT MIN(next_episode_air_at) FROM shows WHERE episodes_synced_at IS NOT NULL "
            "        AND next_episode_air_at > ?), "
            "       (SELECT MIN(next_episode_air_date) FROM shows WHERE episodes_synced_at IS NOT NULL "
            "        AND next_episode_air_at IS NULL AND next_episode_air_date > ?)", (now_at, today))).fetchone()
        moments = []
        if row[0]:
            moments.append(datetime.fromisoformat(row[0].replace("Z", "+00:00")))
        if row[1]:
            try:
                moments.append(datetime.combine(date.fromisoformat(row[1][:10]), time.min, tzinfo=clock.tz()))
            except ValueError:
                pass
        return min(moments) if moments else None
