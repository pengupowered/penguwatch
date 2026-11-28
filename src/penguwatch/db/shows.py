"""Show queries for the repository."""

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple
import aiosqlite
from homeguard.db import ReadSession

from penguwatch.drivers.base import normal_ids
from penguwatch.events import title_ref
from penguwatch.config import member_number
from penguwatch.models import Show, ShowStatus, Priority, MediaType
from penguwatch.db._common import _utcnow
from penguwatch import clock
from penguwatch.release import FIRST_EPISODE_AT_SQL, FIRST_EPISODE_SQL, out_first_sql, out_sql
from penguwatch.db.showquery import ShowQuery, current_members_sql, order_by, where
from penguwatch.db.titles import SEARCH_SOURCE_COLUMNS, refresh_search_text
from penguwatch.textsearch import clean_alt_titles, clean_en_title

# Columns the sync engine / API may write through update_show_fields(). The key "ids" adds or replaces external ids
# (title_ids); ids not given are kept.
UPDATABLE_SHOW_COLUMNS = {
    "media_type", "title", "year", "poster", "banner",
    "overview", "genres_json", "network", "service_id", "service_manual", "status", "priority",
    "simkl_rating", "imdb_rating", "imdb_votes", "user_rating", "total_episodes", "watched_episodes",
    "aired_episodes", "runtime_minutes", "next_episode_air_date", "next_episode_air_at", "next_episode_season",
    "next_episode_number", "next_episode_title", "is_ended", "last_watched", "next_to_watch", "notes",
    "last_watched_at", "episodes_synced_at", "enriched_at", "sequels_json", "en_title", "alt_titles_json",
    "released_on", "imdb_rating_source", "simkl_votes",
}


_MAX_IN_PARAMS = 500  # bound parameters per IN (...) list, well under SQLite's limit


class ShowColumn(NamedTuple):
    """One shows column written by upsert_show.

    `update_sql` is the right-hand side of the UPDATE assignment (None = never touched on update,
    e.g. household-only columns); each `?` in it is bound to the update value, so a template
    with two placeholders binds the value twice. Column names come from this table only;
    values are always bound as parameters."""

    name: str
    insert_value: Callable[[Show, str], Any]
    update_sql: Optional[str] = None
    update_value: Optional[Callable[[Show, str], Any]] = None


def _attr(name: str) -> Callable[[Show, str], Any]:
    return lambda s, now: getattr(s, name)


def _enum(name: str) -> Callable[[Show, str], Any]:
    return lambda s, now: getattr(s, name).value


def _flag(name: str) -> Callable[[Show, str], int]:
    return lambda s, now: 1 if getattr(s, name) else 0


_KEEP_IF_NULL = "COALESCE(?, {c})"
_ALWAYS = "?"
_KEEP_IF_ZERO = "CASE WHEN ? > 0 THEN ? ELSE {c} END"
_KEEP_IF_MANUAL = "CASE WHEN service_manual = 1 THEN service_id ELSE COALESCE(?, service_id) END"


def _col(name, insert_value=None, update_sql=None, update_value=None) -> ShowColumn:
    insert_value = insert_value or _attr(name)
    update_sql = update_sql.format(c=name) if update_sql else None
    return ShowColumn(name, insert_value, update_sql, update_value or insert_value)


_genres_json = lambda s, now: json.dumps(s.genres) if s.genres else "[]"  # noqa: E731

# Order is the INSERT column order. The media_type value differs between the two paths:
# insert falls back to 'show', update passes None so COALESCE keeps the stored value.
SHOW_WRITE_COLUMNS: Tuple[ShowColumn, ...] = (
    _col("media_type", lambda s, now: (s.media_type or MediaType.SHOW).value, _KEEP_IF_NULL,
         lambda s, now: s.media_type.value if s.media_type else None),
    _col("title", update_sql=_ALWAYS),
    _col("en_title", lambda s, now: clean_en_title(s.title, s.en_title), _KEEP_IF_NULL),
    _col("alt_titles_json", lambda s, now: json.dumps(s.alt_titles) if s.alt_titles else None, _KEEP_IF_NULL),
    _col("year", update_sql=_KEEP_IF_NULL),
    _col("poster", update_sql=_KEEP_IF_NULL),
    _col("banner", update_sql=_KEEP_IF_NULL),
    _col("overview", update_sql=_KEEP_IF_NULL),
    _col("genres_json", _genres_json, _ALWAYS),
    _col("network", update_sql=_KEEP_IF_NULL),
    _col("service_id", update_sql=_KEEP_IF_MANUAL),
    _col("service_manual", _flag("service_manual")),
    _col("status", _enum("status"), _ALWAYS),
    _col("priority", _enum("priority")),
    _col("simkl_rating", update_sql=_KEEP_IF_NULL),
    _col("imdb_rating", update_sql=_KEEP_IF_NULL),
    _col("imdb_votes", update_sql=_KEEP_IF_NULL),
    _col("imdb_rating_source", update_sql=_KEEP_IF_NULL),
    _col("simkl_votes", update_sql=_KEEP_IF_NULL),
    _col("released_on", update_sql=_KEEP_IF_NULL),
    _col("user_rating", update_sql=_KEEP_IF_NULL),
    _col("total_episodes", update_sql=_KEEP_IF_ZERO),
    _col("watched_episodes", update_sql=_ALWAYS),
    _col("aired_episodes", update_sql=_KEEP_IF_ZERO),
    _col("runtime_minutes", update_sql=_KEEP_IF_NULL),
    _col("next_episode_air_date", update_sql=_KEEP_IF_NULL),
    _col("next_episode_air_at", update_sql=_KEEP_IF_NULL),
    _col("next_episode_season", update_sql=_KEEP_IF_NULL),
    _col("next_episode_number", update_sql=_KEEP_IF_NULL),
    _col("next_episode_title", update_sql=_KEEP_IF_NULL),
    _col("is_ended", _flag("is_ended"), _ALWAYS),
    _col("last_watched", update_sql=_KEEP_IF_NULL),
    _col("next_to_watch", update_sql=_KEEP_IF_NULL),
    _col("notes"),
    _col("last_watched_at", update_sql=_KEEP_IF_NULL),
    _col("enriched_at"),
    _col("created_at", lambda s, now: now),
    _col("updated_at", lambda s, now: now, _ALWAYS),
)

_SHOW_INSERT_SQL = (
    f"INSERT INTO shows ({', '.join(c.name for c in SHOW_WRITE_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in SHOW_WRITE_COLUMNS)})"
)
_SHOW_UPDATE_SQL = (
    "UPDATE shows SET "
    + ", ".join(f"{c.name} = {c.update_sql}" for c in SHOW_WRITE_COLUMNS if c.update_sql)
    + " WHERE id = ?"
)


async def title_ids_tx(db, show_ids: Optional[Iterable[int]] = None) -> Dict[int, Dict[str, Any]]:
    """{show id: {provider: external id}} for the given titles (all titles when None), on any connection."""
    if show_ids is None:
        cursor = await db.execute("SELECT show_id, provider, external_id FROM title_ids ORDER BY show_id, provider")
        rows = await cursor.fetchall()
    else:
        ids = list(dict.fromkeys(show_ids))
        rows = []
        for start in range(0, len(ids), _MAX_IN_PARAMS):
            chunk = ids[start:start + _MAX_IN_PARAMS]
            cursor = await db.execute(
                f"SELECT show_id, provider, external_id FROM title_ids WHERE show_id IN ({', '.join('?' for _ in chunk)}) "
                "ORDER BY show_id, provider", chunk)
            rows.extend(await cursor.fetchall())
    out: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        out.setdefault(r[0], {})[r[1]] = r[2]
    return out


async def household_tx(db, show_ids: Optional[Iterable[int]] = None) -> Dict[int, List[str]]:
    """{show id: [member ids]} as stored (show_household), for the given titles (all when None), on any connection.
    Unfiltered: ShowsMixin._household_of keeps the current members."""
    if show_ids is None:
        rows = await (await db.execute("SELECT show_id, member_id FROM show_household")).fetchall()
    else:
        ids = list(dict.fromkeys(show_ids))
        rows = []
        for start in range(0, len(ids), _MAX_IN_PARAMS):
            chunk = ids[start:start + _MAX_IN_PARAMS]
            cursor = await db.execute(
                f"SELECT show_id, member_id FROM show_household WHERE show_id IN ({', '.join('?' for _ in chunk)})",
                chunk)
            rows.extend(await cursor.fetchall())
    out: Dict[int, List[str]] = {}
    for r in rows:
        out.setdefault(r[0], []).append(r[1])
    return out


async def write_household_tx(db, show_id: int, member_ids: Iterable[str]) -> None:
    """Replaces who wants a title with `member_ids` (the caller checks them)."""
    await db.execute("DELETE FROM show_household WHERE show_id = ?", (show_id,))
    await db.executemany("INSERT OR IGNORE INTO show_household (show_id, member_id) VALUES (?, ?)",
                         [(show_id, m) for m in dict.fromkeys(member_ids)])


LAST_MEMBER_KEY = "household.last_member"  # app_state: the highest N of person<N> ever given (never reused)


async def members_changed_tx(db, kept: List[str], before: Iterable[str] = ()) -> None:
    """After the household's members change (inside the settings save's transaction): the rows of every id that is
    no longer a member go, a title left with nobody gets the first member, and the highest id given so far (before or
    after the change) is recorded. `kept`: the member ids after the change, in order (at least one); `before`: the
    ids before it."""
    marks = ", ".join("?" for _ in kept)
    await db.execute(f"DELETE FROM show_household WHERE member_id NOT IN ({marks})", kept)
    await db.execute(
        "INSERT OR IGNORE INTO show_household (show_id, member_id) SELECT s.id, ? FROM shows s "
        "WHERE NOT EXISTS (SELECT 1 FROM show_household h WHERE h.show_id = s.id)", (kept[0],))
    top = max(member_number(m) for m in [*kept, *before])
    await db.execute(
        "INSERT INTO app_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
        "value = CASE WHEN CAST(app_state.value AS INTEGER) < CAST(excluded.value AS INTEGER) "
        "THEN excluded.value ELSE app_state.value END", (LAST_MEMBER_KEY, str(top)))


async def title_ref_tx(db, show_id: int) -> Optional[Dict[str, Any]]:
    """events.title_ref for a stored title, read on `db` (a write transaction sees its own rows)."""
    row = await (await db.execute("SELECT id, title, year, media_type FROM shows WHERE id = ?", (show_id,))).fetchone()
    if row is None:
        return None
    return title_ref(row, (await title_ids_tx(db, [show_id])).get(show_id, {}))


async def write_title_ids_tx(db, show_id: int, ids: Dict[str, Any]) -> None:
    """Adds or replaces the given external ids of a title (the others stay)."""
    rows = [(show_id, provider, value) for provider, value in normal_ids(ids).items()]
    if rows:
        await db.executemany(
            "INSERT INTO title_ids (show_id, provider, external_id) VALUES (?, ?, ?) "
            "ON CONFLICT(show_id, provider) DO UPDATE SET external_id = excluded.external_id", rows)


# What a parsed title's fields-set is (the build gives every field; these are the ones the validated build marks set)
_TRUSTED_FIELDS_SET = frozenset(Show.model_fields) - {"interest_score", "interest_reasons"}


@dataclass
class UpkeepTitle:
    """What the background upkeep decides on (sync/enrich.py): a title without parsing it whole. `ids` holds only the
    catalogue providers' ids (all that `catalog_for` looks at); `is_released` is Show.is_released, worked out in SQL."""

    id: int
    title: str
    media_type: MediaType
    status: ShowStatus
    is_ended: bool
    is_released: bool
    released_on: Optional[str]
    enriched_at: Optional[str]
    episodes_synced_at: Optional[str]
    next_episode_air_at: Optional[str]
    next_episode_air_date: Optional[str]
    ids: Dict[str, Any] = field(default_factory=dict)


class ShowsMixin:
    # --- Shows Operations ---

    # The providers whose id identifies a title in this library (the library driver's): a title written without its
    # local id is the stored title with the same id from one of these. Set from config at start-up.
    key_providers: Tuple[str, ...] = ()
    # The household's member ids in order (settings household.members; set at start-up and after each save by
    # set_household_members). A title shows and scores only the current members among its stored ids; one left with
    # none counts as the first member's. None: no household known (tests), every stored id counts.
    household_members: Optional[Tuple[str, ...]] = None

    def set_household_members(self, member_ids: Iterable[str]) -> None:
        """The current members (in order); cached parses made with the previous ones are dropped."""
        self.household_members = tuple(member_ids)
        self.drop_derived()

    def first_member(self) -> str:
        return self.household_members[0] if self.household_members else "person1"

    def _household_of(self, stored: Optional[Iterable[str]]) -> List[str]:
        """A title's people as shown and scored: the current members among `stored`, in the members' order; the first
        member when none is left."""
        stored = list(stored or ())
        if self.household_members is None:
            return sorted(set(stored), key=member_number) or ["person1"]
        wanted = set(stored)
        return [m for m in self.household_members if m in wanted] or [self.first_member()]

    def _new_household(self, requested: Iterable[str]) -> List[str]:
        """What a new title stores: the current members it names, else the first member."""
        return self._household_of(requested) if list(requested or ()) else [self.first_member()]

    async def last_member_number(self) -> int:
        """The highest N of person<N> given so far (the stored mark, and any id a title still carries): a new member
        gets a higher one."""
        db = await self.read_connection()
        row = await (await db.execute("SELECT value FROM app_state WHERE key = ?", (LAST_MEMBER_KEY,))).fetchone()
        mark = int(row[0]) if row and str(row[0]).isdigit() else 0
        ids = await (await db.execute("SELECT DISTINCT member_id FROM show_household")).fetchall()
        return max([mark, *(member_number(r[0]) for r in ids)])

    async def household_removal(self, removed: List[str], kept: List[str]) -> Tuple[int, int]:
        """(titles some of the `removed` ids want, titles among them no one in `kept` wants): what removing those
        people would change."""
        if not removed:
            return 0, 0
        db = await self.read_connection()
        gone = ", ".join("?" for _ in removed)
        stay = ", ".join("?" for _ in kept) or "NULL"
        row = await (await db.execute(
            f"SELECT COUNT(*), COALESCE(SUM(CASE WHEN NOT EXISTS (SELECT 1 FROM show_household k WHERE "
            f"k.show_id = t.show_id AND k.member_id IN ({stay})) THEN 1 ELSE 0 END), 0) "
            f"FROM (SELECT DISTINCT show_id FROM show_household WHERE member_id IN ({gone})) t",
            [*kept, *removed])).fetchone()
        return int(row[0]), int(row[1])

    def _current_member_sql(self) -> Tuple[str, List[Any]]:
        """(" AND h.member_id IN (...)" restricting to the current members, its params); empty when none are known."""
        return current_members_sql(self.household_members)

    def _row_to_show(self, r: aiosqlite.Row, ids: Optional[Dict[str, Any]] = None, trusted: bool = False,
                     household: Optional[Iterable[str]] = None, ratings: Optional[Dict[str, Any]] = None) -> Show:
        """The stored title as a Show. `trusted` skips pydantic's validation (the cached whole-library parse, where
        every value is a stored, already validated one and the enums are converted below); the ids are normalised
        first, as the model's validator would. `household`: its stored member ids (household_tx). `ratings`: its
        custom-source values (trusted parse only; others set .ratings after)."""
        keys = set(r.keys())

        def col(name, default=None):
            return r[name] if name in keys else default

        genres = json.loads(r["genres_json"]) if r["genres_json"] else []
        media_raw = col("media_type") or "show"
        try:
            media_type = MediaType(media_raw)
        except ValueError:
            media_type = MediaType.SHOW
        values = dict(
            id=r["id"],
            ids=normal_ids(ids) if trusted else (ids or {}),
            media_type=media_type,
            title=r["title"],
            en_title=col("en_title"),
            alt_titles=clean_alt_titles(json.loads(col("alt_titles_json") or "[]")),
            year=r["year"],
            poster=r["poster"],
            banner=r["banner"],
            overview=r["overview"],
            genres=genres,
            network=r["network"],
            service_id=r["service_id"],
            service_manual=bool(col("service_manual", 0)),
            status=ShowStatus(r["status"]) if r["status"] else ShowStatus.PLANTOWATCH,
            priority=Priority(r["priority"]) if r["priority"] else Priority.MEDIUM,
            household=self._household_of(household),
            simkl_rating=r["simkl_rating"],
            imdb_rating=r["imdb_rating"],
            imdb_votes=r["imdb_votes"],
            imdb_rating_source=col("imdb_rating_source"),
            simkl_votes=col("simkl_votes"),
            released_on=col("released_on"),
            first_episode_on=col("first_episode_on"),
            first_episode_at=col("first_episode_at"),
            user_rating=r["user_rating"],
            total_episodes=r["total_episodes"] or 0,
            watched_episodes=r["watched_episodes"] or 0,
            aired_episodes=r["aired_episodes"] or 0,
            runtime_minutes=r["runtime_minutes"] or 45,
            next_episode_air_date=r["next_episode_air_date"],
            next_episode_air_at=col("next_episode_air_at"),
            next_episode_season=r["next_episode_season"],
            next_episode_number=r["next_episode_number"],
            next_episode_title=r["next_episode_title"],
            is_ended=bool(r["is_ended"]),
            last_watched=col("last_watched"),
            next_to_watch=col("next_to_watch"),
            notes=r["notes"],
            last_watched_at=r["last_watched_at"],
            episodes_synced_at=col("episodes_synced_at"),
            enriched_at=col("enriched_at"),
            sequels=json.loads(col("sequels_json")) if col("sequels_json") else None,
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )
        if not trusted:
            return Show(**values)
        # Every field given, so pydantic calls (and inspects) no default factory; the fields marked set are those of
        # the validated build plus the ratings (which its callers assign after)
        return Show.model_construct(set(_TRUSTED_FIELDS_SET), ratings=ratings or {}, interest_score=None,
                                    interest_reasons=None, **values)

    async def get_shows(self, query: Optional[ShowQuery] = None, **filters: Any) -> List[Show]:
        """The titles `query` selects, in its order (paging is not done here: `ShowQuery.after_query`). Callers may
        give the fields of `ShowQuery` as keywords instead (`get_shows(status=..., released=True)`)."""
        q = query or ShowQuery(**filters)
        await self._check_rating_sources(q.rating_sources)
        today = clock.today()
        w = where(q, today, self.household_members)
        order, order_params = order_by(q, today, clock.utc_now())
        query_sql = "SELECT s.* FROM shows s" + w.sql() + order
        params = [*w.params, *order_params]

        # Building Show models is most of the cost (~0.1 ms a row), so the parsed library is kept (per title: a write
        # marks only the titles it changed, see DatabaseRepository.write): the query only picks ids and order, and each
        # caller gets copies. The parse and the query run on the cache's own connection, one statement after another,
        # so each sees every commit made before it (see _cache_connection).
        async with self._shows_lock:
            conn = await self._cache_connection()
            by_id = await self._refresh_parsed(conn)
            epoch = self._shows_epoch
            ids = [r[0] for r in await (await conn.execute(query_sql.replace("SELECT s.*", "SELECT s.id", 1), params)).fetchall()]
            if (by_id is not None and by_id is self._shows and epoch == self._shows_epoch
                    and all(i in by_id and i not in self._stale and i not in self._committing for i in ids)):
                picked = [by_id[i] for i in ids]
            else:  # a write landed meanwhile: parse this result directly
                rows = await (await conn.execute(query_sql.replace(
                    "SELECT s.*", f"SELECT s.*, {FIRST_EPISODE_SQL} AS first_episode_on, "
                    f"{FIRST_EPISODE_AT_SQL} AS first_episode_at", 1), params)).fetchall()
                found = [r["id"] for r in rows]
                all_ids = await title_ids_tx(conn, found)
                people = await household_tx(conn, found)
                ratings = await self._title_ratings_of(found, conn)
                return [self._row_to_show(r, all_ids.get(r["id"]), trusted=True, household=people.get(r["id"]),
                                          ratings=ratings.get(r["id"])) for r in rows]
        return [show.model_copy() for show in picked]

    async def _cache_connection(self):
        """The parsed library's own read-only connection, used only under _shows_lock, so its statements never overlap:
        each one starts a fresh read and sees every commit made before it. (On the shared read connection a statement
        that starts while another request's is still being read shares that one's snapshot, which can predate a commit
        that has finished: a title read then would be kept stale.) It is used through homeguard's ReadSession: each
        statement is executed, read and closed in ONE call on the connection's thread, so a request cancelled while its
        statement runs cannot leave a half-read cursor whose snapshot the next statement would share. An in-memory
        database has only its one connection."""
        shared = await self.read_connection()  # (raises once the database is closed)
        if self._database.in_memory:
            return shared
        if self._cache_conn is None:
            conn = await aiosqlite.connect(self.db_path, uri=self.db_path.startswith("file:"))
            try:
                await conn.execute("PRAGMA query_only=ON")
            except BaseException:
                await conn.close()
                raise
            conn.row_factory = aiosqlite.Row
            self._cache_conn = conn
        return ReadSession(self._cache_conn)

    async def _parsed_shows(self) -> Optional[Dict[int, Show]]:
        """The parsed library, brought up to date (see _refresh_parsed)."""
        async with self._shows_lock:
            return await self._refresh_parsed(await self._cache_connection())

    async def _refresh_parsed(self, conn) -> Optional[Dict[int, Show]]:
        """Under _shows_lock: the parsed library, brought up to date: parsed whole when there is none, else only the
        stale titles are read again (concurrent readers wait for it instead of parsing too). None when the whole library
        was dropped while it was being parsed (the caller reads its result directly)."""
        if self._shows is None:
            epoch = self._shows_epoch
            self._stale.clear()  # all of it is read now; a write from here on marks its titles again
            parsed = await self._parse_all_shows(conn)
            if epoch == self._shows_epoch:
                self._shows = parsed
                self._stale |= self._committing  # possibly read before that commit landed
        elif self._stale:
            epoch = self._shows_epoch
            ids = set(self._stale)
            self._stale.clear()
            try:
                fresh = await self._parse_shows(ids, conn)
            except BaseException:
                self._stale |= ids
                raise
            if epoch == self._shows_epoch and self._shows is not None:
                for show_id in ids:
                    if show_id in fresh:
                        self._shows[show_id] = fresh[show_id]
                    else:
                        self._shows.pop(show_id, None)  # removed
                self._stale |= ids & self._committing
        return self._shows

    async def _parse_all_shows(self, db=None) -> Dict[int, Show]:
        """Every title parsed (unvalidated: stored values), on `db` (default: the shared read connection)."""
        db = db or await self.read_connection()
        rows = await (await db.execute(
            f"SELECT s.*, {FIRST_EPISODE_SQL} AS first_episode_on, {FIRST_EPISODE_AT_SQL} AS first_episode_at "
            "FROM shows s")).fetchall()
        ratings = await self._all_title_ratings(db)
        all_ids = await title_ids_tx(db)
        people = await household_tx(db)
        return {r["id"]: self._row_to_show(r, all_ids.get(r["id"]), trusted=True, household=people.get(r["id"]),
                                           ratings=ratings.get(r["id"]))
                for r in rows}

    async def _parse_shows(self, show_ids: Iterable[int], db=None) -> Dict[int, Show]:
        """The parsed titles of these ids (those that exist), as _parse_all_shows builds them."""
        db = db or await self.read_connection()
        ids = list(dict.fromkeys(show_ids))
        rows = []
        for start in range(0, len(ids), _MAX_IN_PARAMS):
            chunk = ids[start:start + _MAX_IN_PARAMS]
            rows.extend(await (await db.execute(
                f"SELECT s.*, {FIRST_EPISODE_SQL} AS first_episode_on, {FIRST_EPISODE_AT_SQL} AS first_episode_at "
                f"FROM shows s WHERE s.id IN ({', '.join('?' for _ in chunk)})", chunk)).fetchall())
        found = [r["id"] for r in rows]
        all_ids = await title_ids_tx(db, found)
        people = await household_tx(db, found)
        ratings = await self._title_ratings_of(found, db)
        return {r["id"]: self._row_to_show(r, all_ids.get(r["id"]), trusted=True, household=people.get(r["id"]),
                                           ratings=ratings.get(r["id"]))
                for r in rows}

    async def upkeep_titles(self, providers: Iterable[str]) -> List[UpkeepTitle]:
        """Every title as the upkeep sees it, in the library's default order (get_shows()), with its ids of
        `providers` (the catalogues'). One query for the titles and one for those ids; no Show is built."""
        db = await self.read_connection()
        today, now = clock.today(), clock.utc_now()
        out, out_params = out_sql(today, now=now)
        out_first, first_params = out_first_sql(today, now=now)
        cursor = await db.execute(
            "SELECT s.id, s.title, s.media_type, s.status, s.is_ended, s.released_on, s.enriched_at, "
            f"s.episodes_synced_at, s.next_episode_air_at, s.next_episode_air_date, COALESCE({out}, 0) AS is_out "
            "FROM shows s ORDER BY CASE s.priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END, "
            f"{out_first}, s.imdb_rating DESC NULLS LAST, s.title ASC", [*out_params, *first_params])
        rows = await cursor.fetchall()
        wanted = sorted({p.strip().lower() for p in providers if p})
        raw: Dict[int, Dict[str, Any]] = {}
        if wanted:
            for r in await (await db.execute(
                    "SELECT show_id, provider, external_id FROM title_ids WHERE lower(trim(provider)) IN "
                    f"({', '.join('?' for _ in wanted)})", wanted)).fetchall():
                raw.setdefault(r[0], {})[r[1]] = r[2]
        titles = []
        for r in rows:
            try:
                media_type = MediaType(r["media_type"] or "show")
            except ValueError:
                media_type = MediaType.SHOW
            titles.append(UpkeepTitle(
                id=r["id"], title=r["title"], media_type=media_type,
                status=ShowStatus(r["status"]) if r["status"] else ShowStatus.PLANTOWATCH,
                is_ended=bool(r["is_ended"]), is_released=bool(r["is_out"]), released_on=r["released_on"],
                enriched_at=r["enriched_at"], episodes_synced_at=r["episodes_synced_at"],
                next_episode_air_at=r["next_episode_air_at"], next_episode_air_date=r["next_episode_air_date"],
                ids=normal_ids(raw.get(r["id"]))))
        return titles

    async def get_show_by_id(self, show_id: int) -> Optional[Show]:
        db = await self.read_connection()
        cursor = await db.execute(
            f"SELECT s.*, {FIRST_EPISODE_SQL} AS first_episode_on, {FIRST_EPISODE_AT_SQL} AS first_episode_at FROM shows s WHERE s.id = ?", (show_id,))
        row = await cursor.fetchone()
        if not row:
            return None
        show = self._row_to_show(row, (await title_ids_tx(db, [show_id])).get(show_id),
                                 household=(await household_tx(db, [show_id])).get(show_id))
        show.ratings = await self.get_title_ratings(show_id)
        return show

    async def count_titles(self) -> int:
        db = await self.read_connection()
        return (await (await db.execute("SELECT COUNT(*) FROM shows")).fetchone())[0]

    async def get_show_by_external_id(self, provider: str, external_id: Any) -> Optional[Show]:
        """The title with this provider's id (the oldest, if several titles share it)."""
        db = await self.read_connection()
        cursor = await db.execute(
            "SELECT show_id FROM title_ids WHERE provider = ? AND external_id = ? ORDER BY show_id LIMIT 1",
            (provider, external_id))
        row = await cursor.fetchone()
        return await self.get_show_by_id(row[0]) if row else None

    async def find_show_by_ids(self, ids: Dict[str, Any], providers: Optional[Iterable[str]] = None) -> Optional[Show]:
        """The stored title one of `ids` identifies, trying `providers` in order (default: key_providers)."""
        for provider in (self.key_providers if providers is None else providers):
            if ids.get(provider) is not None:
                found = await self.get_show_by_external_id(provider, ids[provider])
                if found:
                    return found
        return None

    async def _show_by_id_tx(self, db: aiosqlite.Connection, show_id: int) -> Optional[Show]:
        """get_show_by_id on the write transaction's own connection (sees the rows it has written)."""
        cursor = await db.execute(
            f"SELECT s.*, {FIRST_EPISODE_SQL} AS first_episode_on, {FIRST_EPISODE_AT_SQL} AS first_episode_at FROM shows s WHERE s.id = ?", (show_id,))
        row = await cursor.fetchone()
        if not row:
            return None
        return self._row_to_show(row, (await title_ids_tx(db, [show_id])).get(show_id),
                                 household=(await household_tx(db, [show_id])).get(show_id))

    async def shows_by_external_ids_tx(self, db: aiosqlite.Connection, provider: str,
                                       external_ids: Iterable[Any]) -> Dict[Any, Show]:
        """{external id: Show} for those ids of `provider` that are tracked, read on the write transaction's
        connection. If an id is stored for several titles, the oldest wins (what get_show_by_external_id returns)."""
        ids = list(dict.fromkeys(external_ids))
        found: Dict[Any, Show] = {}
        for start in range(0, len(ids), _MAX_IN_PARAMS):
            chunk = ids[start:start + _MAX_IN_PARAMS]
            cursor = await db.execute(
                f"SELECT t.external_id AS external_id, s.* FROM title_ids t JOIN shows s ON s.id = t.show_id "
                f"WHERE t.provider = ? AND t.external_id IN ({', '.join('?' for _ in chunk)}) ORDER BY s.id",
                [provider, *chunk])
            rows = await cursor.fetchall()
            all_ids = await title_ids_tx(db, [r["id"] for r in rows])
            people = await household_tx(db, [r["id"] for r in rows])
            for row in rows:
                if row["external_id"] not in found:
                    found[row["external_id"]] = self._row_to_show(row, all_ids.get(row["id"]),
                                                                  household=people.get(row["id"]))
        return found

    async def get_external_ids(self, provider: str, media_type: Optional[MediaType] = None) -> Dict[Any, int]:
        """{external id: local id} for the titles that have an id of `provider` (optionally of one media type)."""
        db = await self.read_connection()
        sql = "SELECT t.external_id, s.id FROM title_ids t JOIN shows s ON s.id = t.show_id WHERE t.provider = ?"
        params: List[Any] = [provider]
        if media_type:
            sql += " AND COALESCE(s.media_type, 'show') = ?"
            params.append(media_type.value)
        cursor = await db.execute(sql + " ORDER BY s.id DESC", params)  # the oldest title wins a shared id
        return {r[0]: r[1] for r in await cursor.fetchall()}

    async def upsert_show(self, show: Show) -> int:
        """Inserts a new show, or refreshes catalogue data of an existing one.

        Household-only fields (priority, who wants it, notes, manual service pick)
        are never overwritten for existing rows; change them with update_show_metadata(). A new title is for the
        current members its `household` names, else for the first member.
        """
        if not show.service_id:
            show.service_id = await self.match_service_by_network(show.network, title=show.title)
        async with self.write() as db:  # the existence check and the write are one transaction
            return await self._upsert_show_tx(db, show)

    async def _upsert_show_tx(self, db: aiosqlite.Connection, show: Show) -> int:
        """upsert_show inside an open write transaction (service matching is the caller's job)."""
        now = _utcnow()
        existing_id = None
        before = None
        columns = "id, status, user_rating"
        if show.id:
            r = await (await db.execute(f"SELECT {columns} FROM shows WHERE id = ?", (show.id,))).fetchone()
            if r:
                existing_id, before = r["id"], r
        else:
            for provider in self.key_providers:
                if show.ids.get(provider) is None:
                    continue
                r = await (await db.execute(
                    f"SELECT {', '.join('s.' + c for c in columns.split(', '))} FROM title_ids t "
                    "JOIN shows s ON s.id = t.show_id WHERE t.provider = ? AND t.external_id = ? ORDER BY s.id LIMIT 1",
                    (provider, show.ids[provider]))).fetchone()
                if r:
                    existing_id, before = r["id"], r
                    break

        if existing_id:
            params = []
            for col in SHOW_WRITE_COLUMNS:
                if col.update_sql:
                    params.extend([col.update_value(show, now)] * col.update_sql.count("?"))
            await db.execute(_SHOW_UPDATE_SQL, (*params, existing_id))
            await write_title_ids_tx(db, existing_id, show.ids)
            await refresh_search_text(db, existing_id)
            new_rating = show.user_rating if show.user_rating is not None else before["user_rating"]  # (keep if null)
            if self._event_listeners:
                self._queue_change_events(await title_ref_tx(db, existing_id), before["status"], show.status.value,
                                          before["user_rating"], new_rating)
            return existing_id

        cursor = await db.execute(_SHOW_INSERT_SQL, tuple(col.insert_value(show, now) for col in SHOW_WRITE_COLUMNS))
        show_id = cursor.lastrowid
        await write_household_tx(db, show_id, self._new_household(show.household))
        await write_title_ids_tx(db, show_id, show.ids)
        await refresh_search_text(db, show_id)
        self.queue_event("title.added", {"title": title_ref({
            "id": show_id, "title": show.title, "year": show.year,
            "media_type": (show.media_type or MediaType.SHOW).value}, show.ids), "status": show.status.value})
        return show_id

    def _queue_change_events(self, title: Optional[Dict[str, Any]], old_status: Optional[str],
                             new_status: Optional[str], old_rating: Optional[float],
                             new_rating: Optional[float]) -> None:
        """title.status_changed / title.rating_changed for a title written inside the open transaction (`title`:
        its events.title_ref)."""
        if not self._event_listeners or title is None:
            return
        if old_status != new_status and new_status is not None:
            self.queue_event("title.status_changed", {"title": title, "from": old_status, "to": new_status})
        if old_rating != new_rating:
            self.queue_event("title.rating_changed", {"title": title, "source": "user", "from": old_rating, "to": new_rating})

    async def update_show_fields(self, show_id: int, fields: Dict[str, Any]) -> None:
        """Writes only the given columns (whitelisted) and, under "ids", external ids. Used by the sync engine."""
        if not any(k in UPDATABLE_SHOW_COLUMNS for k in fields) and not fields.get("ids"):
            return
        async with self.write() as db:
            await self._update_show_fields_tx(db, show_id, fields)

    async def _update_show_fields_tx(self, db: aiosqlite.Connection, show_id: int, fields: Dict[str, Any]) -> None:
        """update_show_fields inside an open write transaction."""
        cols = {k: v for k, v in fields.items() if k in UPDATABLE_SHOW_COLUMNS}
        ids = fields.get("ids")
        if not cols and not ids:
            return
        if ids:
            await write_title_ids_tx(db, show_id, ids)
        if not cols:
            return
        before = None
        if self._event_listeners and ("status" in cols or "user_rating" in cols):
            before = await (await db.execute(
                "SELECT status, user_rating FROM shows WHERE id = ?", (show_id,))).fetchone()
        sets = ", ".join(f"{k} = ?" for k in cols)
        params = list(cols.values()) + [_utcnow(), show_id]
        await db.execute(f"UPDATE shows SET {sets}, updated_at = ? WHERE id = ?", params)
        if before is not None:
            self._queue_change_events(await title_ref_tx(db, show_id), before["status"],
                                      cols.get("status", before["status"]),
                                      before["user_rating"], cols.get("user_rating", before["user_rating"]))
        if SEARCH_SOURCE_COLUMNS & cols.keys():
            await refresh_search_text(db, show_id)

    async def get_show_season_size(self, show: Show) -> int:
        """Estimates episodes per season for a show (used only when the episode list is unknown)."""
        if show.id:
            db = await self.read_connection()
            cursor = await db.execute(
                """
                SELECT season, count(*) as ep_count
                FROM episodes
                WHERE show_id = ? AND season > 0
                GROUP BY season
                HAVING ep_count > 0
                ORDER BY count(*) DESC
                LIMIT 1
                """,
                (show.id,),
            )
            row = await cursor.fetchone()
            if row and row["ep_count"] > 0 and show.episodes_synced_at:
                return row["ep_count"]

        if show.media_type == MediaType.ANIME or "Anime" in show.genres:
            return 12
        if 0 < show.total_episodes <= 12:
            return show.total_episodes
        return 10

    async def update_show_progress(self, show_id: int, watched_episodes: int) -> Optional[Show]:
        now = _utcnow()
        async with self.write() as db:
            await db.execute(
                """
                UPDATE shows SET
                    watched_episodes = ?,
                    last_watched_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (watched_episodes, now, now, show_id),
            )
        return await self.get_show_by_id(show_id)

    async def increment_show_episode(self, show_id: int) -> Optional[Show]:
        show = await self.get_show_by_id(show_id)
        if not show:
            return None
        new_watched = show.watched_episodes + 1
        if show.aired_episodes > 0:
            new_watched = min(new_watched, show.aired_episodes)
        return await self.update_show_progress(show_id, new_watched)

    async def update_show_metadata(
        self,
        show_id: int,
        status: Optional[ShowStatus] = None,
        priority: Optional[Priority] = None,
        household: Optional[Iterable[str]] = None,
        service_id: Optional[str] = None,
        network: Optional[str] = None,
        user_rating: Optional[float] = None,
        notes: Optional[str] = None,
        clear_user_rating: bool = False,
    ) -> Optional[Show]:
        updates = ["updated_at = ?"]
        params: List[Any] = [_utcnow()]

        if status is not None:
            updates.append("status = ?")
            params.append(status.value)
        if priority is not None:
            updates.append("priority = ?")
            params.append(priority.value)
        household = list(household) if household is not None else None
        if service_id is not None:
            # Empty string = "unassigned"; either way it's now a manual choice
            updates.append("service_id = ?")
            params.append(service_id or None)
            updates.append("service_manual = 1")
        if network is not None:
            updates.append("network = ?")
            params.append(network)
        if clear_user_rating:
            updates.append("user_rating = NULL")
        elif user_rating is not None:
            updates.append("user_rating = ?")
            params.append(user_rating)
        if notes is not None:
            updates.append("notes = ?")
            params.append(notes)

        params.append(show_id)
        async with self.write() as db:
            before = None
            if self._event_listeners and (status is not None or clear_user_rating or user_rating is not None):
                before = await (await db.execute(
                    "SELECT status, user_rating FROM shows WHERE id = ?", (show_id,))).fetchone()
            await db.execute(f"UPDATE shows SET {', '.join(updates)} WHERE id = ?", params)
            if household:  # the caller checked the ids (current members, at least one)
                await write_household_tx(db, show_id, household)
            if network is not None:
                await refresh_search_text(db, show_id)
            if before is not None:
                new_rating = None if clear_user_rating else (user_rating if user_rating is not None else before["user_rating"])
                self._queue_change_events(await title_ref_tx(db, show_id), before["status"],
                                          status.value if status is not None else before["status"],
                                          before["user_rating"], new_rating)
        return await self.get_show_by_id(show_id)

    async def delete_show(self, show_id: int) -> bool:
        async with self.write() as db:
            cursor = await db.execute("DELETE FROM shows WHERE id = ?", (show_id,))
            await db.execute("DELETE FROM sync_outbox WHERE show_id = ? AND op != 'remove'", (show_id,))
        return cursor.rowcount > 0

