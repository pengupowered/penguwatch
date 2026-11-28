"""Database repository for PenguWatch."""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Set, Tuple, TypeVar
import aiosqlite

from homeguard.db import Database, ReadSession
from penguwatch import clock
from penguwatch.interest import build_profile
from penguwatch.models import ServiceConfig, ShowStatus
from penguwatch.db.migrations import run_migrations
from penguwatch.db._common import _utcnow
from penguwatch.db.services import ServicesMixin, seed_services
from penguwatch.db.settings import SettingsMixin
from penguwatch.db.prices import PricesMixin, record_price
from penguwatch.db.shows import ShowsMixin, UPDATABLE_SHOW_COLUMNS
from penguwatch.db.titles import TitlesMixin
from penguwatch.db.episodes import EpisodesMixin, format_episode_code
from penguwatch.db.views import ViewsMixin
from penguwatch.db.outbox import OutboxMixin
from penguwatch.db.state import StateMixin
from penguwatch.db.reports import ReportsMixin
from penguwatch.db.history import HistoryMixin
from penguwatch.db.ratings import RatingsMixin
from penguwatch.db.events import EventsMixin
from penguwatch.drivers import DEFAULT_LIBRARY

logger = logging.getLogger("penguwatch.db")

T = TypeVar("T")

# The tables a parsed Show is built from (db/shows.py _row_to_show), each with the column that holds the title's id.
# The writer connection records, by TEMP triggers on them, every title a write transaction changed: write() reads
# that set before the commit, and the parsed-library cache re-reads only those titles (see _capture_sql).
TITLE_TABLES: Dict[str, str] = {
    "shows": "id", "episodes": "show_id", "title_ids": "show_id", "show_household": "show_id",
    "title_ratings": "show_id",
}
TOUCHED_TABLE = "pw_touched"
# A write that touched more titles than this (and than half the cached library) drops the whole cache instead: one
# full parse is then about as cheap as re-reading them one batch at a time.
BULK_TITLES = 500


def minute_key() -> str:
    """The household's day and the UTC minute, for derived() keys of values that move with the clock: such a value is
    reused for at most a minute (and never across a day or zone change, nor when a test moves the clock)."""
    return f"{clock.today().isoformat()}:{clock.utc_now().strftime('%Y-%m-%dT%H:%M')}"


def _capture_sql() -> List[str]:
    """The TEMP table and triggers that record the ids of the titles a statement changed (writer connection only)."""
    # No key on the table: a trigger's own conflict clause gives way to the outer statement's (an upsert's ON CONFLICT
    # would turn an OR IGNORE into a failure), so every change appends a row and the reader takes the distinct ids.
    sql = [f"CREATE TEMP TABLE IF NOT EXISTS {TOUCHED_TABLE} (show_id INTEGER, tbl TEXT)"]
    for table, column in TITLE_TABLES.items():
        for event, rows in (("INSERT", ("new",)), ("UPDATE", ("old", "new")), ("DELETE", ("old",))):
            # a trigger's statements take unqualified names: the TEMP table is found first
            body = " ".join(f"INSERT INTO {TOUCHED_TABLE} (show_id, tbl) VALUES ({r}.{column}, '{table}');"
                            for r in rows)
            sql.append(f"CREATE TEMP TRIGGER IF NOT EXISTS pw_touch_{table}_{event.lower()} AFTER {event} "
                       f"ON main.{table} BEGIN {body} END")
    return sql


class DatabaseRepository(
    ServicesMixin, PricesMixin, ShowsMixin, TitlesMixin, EpisodesMixin, ViewsMixin, OutboxMixin, StateMixin, ReportsMixin,
    RatingsMixin, EventsMixin, HistoryMixin, SettingsMixin,
):
    def __init__(self, db_path: str, key_providers: Tuple[str, ...] = (DEFAULT_LIBRARY,)):
        self.db_path = db_path
        self.key_providers = tuple(key_providers)
        # One writer connection (write() takes turns, so one coroutine's commit never commits another's
        # half-done work) and one read-only connection, which never sees uncommitted rows. WAL, so reads
        # and the writer do not block each other.
        self._database = Database(
            db_path, pragmas=("synchronous=NORMAL",), wal=True, row_factory=aiosqlite.Row, foreign_keys=True
        )
        # Derived data (e.g. the taste profile) is cached against this counter, which every write transaction bumps.
        self._data_version = 0
        self._derived: Dict[str, Tuple[Any, Any]] = {}
        # The parsed library ({show id: Show}, db/shows.py), kept per title: a write marks the titles it changed stale
        # (captured by the triggers of _capture_sql) and the next read re-reads only those. None: parse it all.
        self._shows: Optional[Dict[int, Any]] = None
        self._stale: Set[int] = set()
        self._committing: Set[int] = set()  # the titles of the transaction being committed (stale until it is done)
        self._shows_epoch = 0  # bumped whenever the whole cache is dropped; a parse started before is not kept
        self._shows_lock = asyncio.Lock()
        self._cache_conn: Optional[aiosqlite.Connection] = None  # the parsed library's own reader (_cache_connection)
        self._capture = False  # the writer connection records the touched titles (set up by initialize())
        # Per title table, a counter bumped by every write transaction that changed rows of it (all of them when that
        # is not known): for derived values that depend on a few title tables only (derived(depends=...))
        self._table_versions: Dict[str, int] = {table: 0 for table in TITLE_TABLES}
        self._event_listeners = []
        self._pending_events = []
        # Set after a committed write that recomputed or changed air times (sync/airwaker.py waits on it)
        self.air_changed = asyncio.Event()
        self._air_dirty = False

    @asynccontextmanager
    async def write(self) -> AsyncIterator[aiosqlite.Connection]:
        """One logical write transaction: exclusive, committed on success, rolled back on error.

        Every statement that changes data goes through here. Reads use read_connection() and never wait for it
        (nor see its uncommitted rows: do not read back what the block wrote through a repository read method,
        use `db`). Not re-entrant: do not call another write method (or write()) from inside the block.
        """
        committed = False
        touched: Optional[Tuple[Set[int], Set[str]]] = None  # (title ids, tables); None: not known, all of them
        try:
            async with self._database.write() as db:
                yield db
                touched = await self._drain_touched(db)
                self._titles_changed(touched[0] if touched else None, committing=True)  # a read meanwhile is not kept
            committed = True
        finally:
            self._data_version += 1  # after the commit; also after an error, as an explicit commit may have run
            if not committed:
                touched = None  # the in-memory database's reader may have seen rows that were rolled back
            for table in (touched[1] if touched else TITLE_TABLES):
                self._table_versions[table] += 1
            # after the commit as well: a title read between the commit and here is read again
            self._titles_changed(touched[0] if touched else None)
            self._committing = set()
            self._publish_pending(committed)  # events queued by the block go out only if it committed
            if self._air_dirty:
                self._air_dirty = False
                if committed:
                    self.air_changed.set()

    async def _drain_touched(self, db: aiosqlite.Connection) -> Optional[Tuple[Set[int], Set[str]]]:
        """(ids of the titles, names of the title tables) the open transaction changed, as the capture triggers
        recorded them; forgets them. None when nothing records them (the repository was not initialized)."""
        if not self._capture:
            return None
        rows = await (await db.execute(f"DELETE FROM temp.{TOUCHED_TABLE} RETURNING show_id, tbl")).fetchall()
        return {r[0] for r in rows}, {r[1] for r in rows}

    def _titles_changed(self, ids: Optional[Set[int]], committing: bool = False) -> None:
        """Marks these titles' parsed entries stale (None, or a bulk change: the whole parsed library)."""
        if ids is None or len(ids) > max(BULK_TITLES, len(self._shows or ()) // 2):
            self.drop_parsed_shows()
            return
        self._stale |= ids
        if committing:
            self._committing = set(ids)

    def drop_parsed_shows(self) -> None:
        """Drops the whole parsed library: the next read parses it all again."""
        self._shows = None
        self._stale.clear()
        self._shows_epoch += 1

    def drop_derived(self) -> None:
        """Forgets every cached value (the parsed library too). For writes that did not go through write()."""
        self._derived.clear()
        for table in self._table_versions:
            self._table_versions[table] += 1
        self.drop_parsed_shows()

    async def _install_capture(self) -> None:
        """Creates the touched-titles table and triggers on the writer connection (after the migrations: they are
        on the migrated tables). Recursive triggers, so that a REPLACE's implicit delete is recorded too. Without all of
        the tables (an older release's migrations, as tests run them) nothing is recorded and every write drops the
        whole parsed library."""
        async with self._database.write() as db:
            present = {r[0] for r in await (await db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")).fetchall()}
            if not set(TITLE_TABLES) <= present:
                self._capture = False
                return
            await db.execute("PRAGMA recursive_triggers=ON")
            for sql in _capture_sql():
                await db.execute(sql)
            await db.execute(f"DELETE FROM temp.{TOUCHED_TABLE}")
        self._capture = True

    async def derived(self, key: str, build: Callable[[], Awaitable[T]], family: Optional[str] = None,
                      depends: Optional[Tuple[str, ...]] = None) -> T:
        """A value computed from the database, reused until the next write transaction (single writer process).
        `family`: a key prefix; when this key is built, the other keys of the family are dropped (keys that carry a
        date or a time, so the old ones do not pile up). `depends`: the value reads only these title tables
        (TITLE_TABLES): it is reused until a write changes one of them (any other write leaves it)."""
        def current():
            return tuple(self._table_versions[t] for t in depends) if depends else self._data_version

        hit = self._derived.get(key)
        if hit is not None and hit[0] == current():
            return hit[1]
        if family:
            for old in [k for k in self._derived if k.startswith(family) and k != key]:
                del self._derived[old]
        version = current()
        value = await build()
        self._derived[key] = (version, value)
        return value

    async def taste_profile(self):
        """The interest profile of the whole library, rebuilt only after a write."""
        return await self.derived("taste_profile", lambda: self._build_taste_profile())

    async def _build_taste_profile(self):
        # Only what the profile reads, without parsing whole rows into validated models (same order as the
        # default library listing, so the float sums come out identical).
        db = await self.read_connection()
        cursor = await db.execute(
            "SELECT status, watched_episodes, user_rating, genres_json FROM shows "
            "ORDER BY CASE priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END, "
            "imdb_rating DESC NULLS LAST, title ASC"
        )
        return build_profile(
            SimpleNamespace(  # duck-typed Show: just the fields the profile reads
                status=ShowStatus(r["status"]) if r["status"] else ShowStatus.PLANTOWATCH,
                watched_episodes=r["watched_episodes"] or 0,
                user_rating=r["user_rating"],
                genres=json.loads(r["genres_json"]) if r["genres_json"] else [],
            )
            for r in await cursor.fetchall()
        )

    async def initialize(self, default_services: Optional[List[ServiceConfig]] = None):
        """Creates the database file's folder and runs the pending migrations. The app seeds nothing here any more:
        the one-time settings import hands config.yaml's services over once (penguwatch.settings.importer), and the
        catalogue refreshes the untouched ones. `default_services` is for tests only: those rows are upserted as the
        import would (db.services.seed_services, not marked edited)."""
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        async with self.write() as db:
            await run_migrations(db)
            if default_services:
                await seed_services(db, default_services, user_edited=False)
            await db.execute("PRAGMA optimize")  # refreshes the planner's statistics where they have gone stale
        await self._install_capture()
        self.drop_derived()
        self._harden_file_modes()

    async def optimize(self) -> None:
        """Refreshes the query planner's statistics where they have gone stale (PRAGMA optimize: analyses only the
        tables that changed enough; the worker runs it daily, as the app may run for weeks)."""
        async with self.write() as db:
            await db.execute("PRAGMA optimize")

    def _harden_file_modes(self) -> None:
        """The database holds credentials: the file and its WAL/SHM siblings are for the app's user only."""
        if self.db_path == ":memory:":
            return
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(self.db_path + suffix, 0o600)
            except OSError:
                pass  # absent (no WAL yet) or a filesystem without modes

    async def get_connection(self) -> aiosqlite.Connection:
        """The raw writer connection, without the write lock or the commit: for the in-memory export and tests.
        Application writes use write(); reads use read_connection()."""
        return await self._database.writer()

    async def read_connection(self) -> ReadSession:
        """The read-only connection every read goes through (fetches whole results, sees committed rows only)."""
        return await self._database.reader()

    async def close(self):
        async with self._shows_lock:
            if self._cache_conn is not None:
                await self._cache_conn.close()
                self._cache_conn = None
        await self._database.close()
