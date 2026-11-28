"""The parsed library is kept per title: a write re-reads only the titles it changed, and no write path can leave a
parsed title stale (the writer connection records every changed title; see DatabaseRepository.write)."""

import inspect
import re
from types import SimpleNamespace

import pytest

from penguwatch.db import repository as repository_module
from penguwatch.db.repository import TITLE_TABLES, DatabaseRepository
from penguwatch.db.shows import members_changed_tx
from penguwatch.drivers.base import BuiltinRatingSource, SyncOp
from penguwatch.models import MediaType, Priority, ServiceConfig, Show, ShowStatus
from penguwatch.ratings import RatingSourceSpec, RatingValue
from penguwatch.settings.document import SettingsDocument


@pytest.fixture
async def repo(make_repo):
    r = await make_repo("titles.db", [ServiceConfig(id="svc", name="Svc", monthly_cost=5.0, is_active=True)])
    r.set_household_members(["person1", "person2"])
    return r


async def _library(repo):
    """Three titles with episodes, ids, two people and custom ratings: every input of a parsed title is present."""
    await repo.create_rating_source(RatingSourceSpec(id="critics", name="Critics", label="CR", show_on_cards=True,
                                                     scale_min=0, scale_max=100, decimals=0))
    a = await repo.upsert_show(Show(ids={"simkl": 1, "imdb": "tt1"}, title="Alpha", status=ShowStatus.WATCHING,
                                    household=["person1", "person2"], genres=["Drama"], aired_episodes=2))
    b = await repo.upsert_show(Show(ids={"simkl": 2}, title="Beta", media_type=MediaType.ANIME,
                                    status=ShowStatus.COMPLETED, household=["person2"]))
    c = await repo.upsert_show(Show(ids={"simkl": 3}, title="Gamma", status=ShowStatus.PLANTOWATCH))
    await repo.upsert_episode_list(a, [{"season": 1, "number": n, "air_date": f"2020-01-0{n}"} for n in (1, 2)]
                                   + [{"season": 1, "number": 3, "air_date": "2099-01-10"}])
    await repo.upsert_episode_list(b, [{"season": 1, "number": 1, "air_date": "2021-05-01",
                                        "air_at": "2021-05-01T12:00:00Z"}])
    await repo.update_show_fields(a, {"episodes_synced_at": "2026-01-01T00:00:00+00:00"})
    await repo.set_title_ratings("critics", {a: RatingValue(value=80), b: RatingValue(value=60)})
    await repo.enqueue_outbox("simkl", SyncOp(kind="status", media_type="show", ids={"simkl": 1}, status="watching"),
                              a, 1)
    return SimpleNamespace(a=a, b=b, c=c)


async def _assert_cache_is_fresh(repo):
    """The kept parse equals a parse from scratch, title by title (every field, first episodes included)."""
    cached = await repo._parsed_shows()
    fresh = await repo._parse_all_shows()
    assert cached is not None
    assert {i: s.model_dump(mode="json") for i, s in cached.items()} == \
        {i: s.model_dump(mode="json") for i, s in fresh.items()}
    for show_id, show in fresh.items():
        assert (cached[show_id].first_episode_on, cached[show_id].first_episode_at) == \
            (show.first_episode_on, show.first_episode_at), show_id
        assert cached[show_id] == show


def _sync_op(kind="status", **kw):
    return SyncOp(kind=kind, media_type="show", ids={"simkl": 1}, **kw)


async def _save_members(r, c):
    """A settings save that removes a member: its `also` rewrites show_household in bulk (as the settings manager does)."""
    current = await r.settings_revision()
    await r.save_settings(current, {}, {}, "test", lambda old, new: "members",
                          also=lambda db: members_changed_tx(db, ["person1"], ["person1", "person2"]))


async def _upsert_service(r, c):
    await r.upsert_service(ServiceConfig(id="svc2", name="Svc 2", monthly_cost=3.0))


# Every repository method that opens a write transaction, with a call that changes something. The test below finds the
# methods by reading the source: a new write method fails it until it is listed here.
CALLS = {
    "upsert_episode_list": lambda r, c: r.upsert_episode_list(c.c, [{"season": 1, "number": 1, "air_date": "2010-02-03"}]),
    "set_episodes_watched": lambda r, c: r.set_episodes_watched(c.a, [(1, 1), (1, 7)], True),
    "replace_watched_episodes": lambda r, c: r.replace_watched_episodes(c.a, [(1, 2, "2026-01-02")]),
    "recompute_progress_from_episodes": lambda r, c: r.recompute_progress_from_episodes(c.a),
    "apply_scheduled_time": lambda r, c: r.apply_scheduled_time(c.a, 1, 3, "2099-01-11", "2099-01-11T20:00:00Z"),
    "enqueue_outbox": lambda r, c: r.enqueue_outbox("simkl", _sync_op(status="completed"), c.b, 2),
    "delete_outbox": lambda r, c: r.delete_outbox(1),
    "delete_outbox_many": lambda r, c: r.delete_outbox_many([1]),
    "fail_outbox": lambda r, c: r.fail_outbox(1, "boom", "2099-01-01T00:00:00"),
    "approve_outbox": lambda r, c: r.approve_outbox(),
    "delete_outbox_ids": lambda r, c: r.delete_outbox_ids([1]),
    "resolve_flagged_outbox": lambda r, c: r.resolve_flagged_outbox("simkl", set()),
    "mark_solo": lambda r, c: r.mark_solo([1]),
    "release_outbox_backoff": lambda r, c: r.release_outbox_backoff(),
    "clear_outbox": lambda r, c: r.clear_outbox(),
    "create_rating_source": lambda r, c: r.create_rating_source(RatingSourceSpec(
        id="friends", name="Friends", label="FR", scale_min=0, scale_max=10, decimals=1)),
    "update_rating_source": lambda r, c: r.update_rating_source("critics", {"name": "Critics 2"}),
    "delete_rating_source": lambda r, c: r.delete_rating_source("critics"),  # its values go by cascade
    "seed_builtin_rating_sources": lambda r, c: r.seed_builtin_rating_sources([BuiltinRatingSource(
        id="mal", name="MAL", label="MAL")]),
    "seed_rating_sources": lambda r, c: r.seed_rating_sources([RatingSourceSpec(
        id="critics", name="Critics", label="CR", scale_min=0, scale_max=100, decimals=0)]),
    "set_title_ratings": lambda r, c: r.set_title_ratings("critics", {c.c: RatingValue(value=10), c.a: RatingValue(value=81)}),
    "clear_source_ratings": lambda r, c: r.clear_source_ratings("critics"),
    "delete_title_rating": lambda r, c: r.delete_title_rating("critics", c.b),
    "initialize": lambda r, c: r.initialize(),
    "upsert_service": _upsert_service,
    "set_service_active": lambda r, c: r.set_service_active("svc", False),
    "initialize_settings": lambda r, c: r.initialize_settings(SettingsDocument(values={"notify.hour": 7}), "import", []),
    "save_settings": _save_members,
    "upsert_show": lambda r, c: r.upsert_show(Show(ids={"simkl": 2}, title="Beta renamed", status=ShowStatus.HOLD)),
    "update_show_fields": lambda r, c: r.update_show_fields(c.c, {"network": "HBO", "ids": {"tmdb": 9}}),
    "update_show_progress": lambda r, c: r.update_show_progress(c.a, 1),
    "update_show_metadata": lambda r, c: r.update_show_metadata(c.b, priority=Priority.HIGH, household=["person1"],
                                                                user_rating=7.0),
    "delete_show": lambda r, c: r.delete_show(c.b),
    "set_state": lambda r, c: r.set_state("k", "v"),
    "delete_state": lambda r, c: r.delete_state("k"),
    "delete_states_before": lambda r, c: r.delete_states_before("k", "z"),
    "set_states": lambda r, c: r.set_states({"k": "v", "j": None}),
    "update_show_titles": lambda r, c: r.update_show_titles(c.a, "Alpha (EN)", ["Alfa"]),
    "store_details": lambda r, c: r.store_details(c.c, {"network": "HBO", "ids": {"tvdb": 4}},
                                                  {"critics": RatingValue(value=42)}, ("Gamma EN", ["G"])),
    "optimize": lambda r, c: r.optimize(),
}


def _write_methods():
    """The names of the repository's methods whose body opens a write transaction (self.write())."""
    found = set()
    for cls in DatabaseRepository.__mro__:
        if not cls.__module__.startswith("penguwatch.db"):
            continue
        for name, member in vars(cls).items():
            if inspect.iscoroutinefunction(member) and "self.write(" in inspect.getsource(member):
                found.add(name)
    return found


def test_every_write_method_has_a_call_in_the_table():
    assert _write_methods() == set(CALLS)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", sorted(CALLS))
async def test_after_every_write_method_the_kept_parse_equals_a_fresh_one(repo, method):
    c = await _library(repo)
    await repo.get_shows()  # the parse is kept
    await _assert_cache_is_fresh(repo)
    await CALLS[method](repo, c)
    await _assert_cache_is_fresh(repo)
    titles = {s.id: s for s in await repo.get_shows()}
    assert titles == {s.id: s for s in (await repo._parse_all_shows()).values()}


@pytest.mark.asyncio
async def test_the_cases_above_change_what_they_should(repo):
    """The calls of the table do change parsed titles where they write title data (or the test proves nothing)."""
    c = await _library(repo)
    def dump(parsed):  # (first_episode_* are left out of model_dump)
        return {i: (s.model_dump(mode="json"), s.first_episode_on, s.first_episode_at) for i, s in parsed.items()}

    before = dump(await repo._parse_all_shows())
    changed = {}
    for method in ("upsert_episode_list", "apply_scheduled_time", "delete_rating_source", "save_settings",
                   "upsert_show", "update_show_fields", "update_show_titles", "delete_show"):
        await CALLS[method](repo, c)
        after = dump(await repo._parse_all_shows())
        changed[method] = after != before
        before = after
    assert all(changed.values()), changed


@pytest.mark.asyncio
async def test_first_episode_fields_follow_an_episode_change(repo):
    c = await _library(repo)
    await repo.get_shows()
    await CALLS["upsert_episode_list"](repo, c)
    await CALLS["apply_scheduled_time"](repo, c)
    parsed = await repo._parsed_shows()
    assert parsed[c.c].first_episode_on == "2010-02-03"
    assert parsed[c.a].first_episode_at == "2099-01-11T20:00:00Z"


# --- what is captured --------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_every_table_a_title_is_built_from_records_its_changes(repo):
    """Every table that holds title data (a foreign key to shows, or shows itself) has the capture triggers."""
    db = await repo.get_connection()
    tables = [r[0] for r in await (await db.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")).fetchall()]
    referencing = {"shows"}
    for table in tables:
        for fk in await (await db.execute(f"PRAGMA foreign_key_list({table})")).fetchall():
            if fk[2] == "shows":
                referencing.add(table)
    assert referencing == set(TITLE_TABLES)
    triggers = {r[0] for r in await (await db.execute(
        "SELECT tbl_name || ':' || name FROM sqlite_temp_master WHERE type = 'trigger'")).fetchall()}
    for table in TITLE_TABLES:
        for event in ("insert", "update", "delete"):
            assert f"{table}:pw_touch_{table}_{event}" in triggers


@pytest.mark.asyncio
async def test_the_parse_reads_only_captured_tables(repo):
    c = await _library(repo)
    db = await repo.read_connection()
    statements = []
    await db.set_trace_callback(statements.append)
    try:
        await repo._parse_all_shows()
        await repo._parse_shows([c.a, c.b])
    finally:
        await db.set_trace_callback(None)
    read = {t.lower() for s in statements for t in re.findall(r"\b(?:FROM|JOIN)\s+(\w+)", s, re.IGNORECASE)}
    assert read and read <= set(TITLE_TABLES), read


@pytest.mark.asyncio
@pytest.mark.parametrize("sql", [
    "UPDATE shows SET title = 'Raw' WHERE id = {a}",
    "UPDATE episodes SET air_date = '1999-01-01' WHERE show_id = {a} AND number = 1",
    "DELETE FROM episodes WHERE show_id = {b}",
    "INSERT INTO title_ids (show_id, provider, external_id) VALUES ({c}, 'tvdb', 5) "
    "ON CONFLICT(show_id, provider) DO UPDATE SET external_id = excluded.external_id",
    "DELETE FROM show_household WHERE member_id = 'person2'",
    "INSERT INTO title_ratings (show_id, source_id, value) VALUES ({c}, 'critics', 1) "
    "ON CONFLICT(show_id, source_id) DO UPDATE SET value = excluded.value",
    "DELETE FROM rating_sources WHERE id = 'critics'",
    "DELETE FROM shows WHERE id = {a}",
])
async def test_raw_sql_inside_a_write_block_is_captured(repo, sql):
    """sync/pull.py and the settings import write inside repository.write() with their own SQL: captured as well."""
    c = await _library(repo)
    await repo.get_shows()
    async with repo.write() as db:
        await db.execute(sql.format(a=c.a, b=c.b, c=c.c))
    await _assert_cache_is_fresh(repo)


@pytest.mark.asyncio
async def test_a_raw_connection_write_is_picked_up_by_the_next_write(repo):
    c = await _library(repo)
    await repo.get_shows()
    db = await repo.get_connection()
    await db.execute("UPDATE shows SET title = 'Outside' WHERE id = ?", (c.c,))
    await db.commit()
    await repo.set_state("any", "write")
    await _assert_cache_is_fresh(repo)


@pytest.mark.asyncio
async def test_a_failed_write_drops_the_whole_parse(repo):
    c = await _library(repo)
    await repo.get_shows()
    with pytest.raises(RuntimeError):
        async with repo.write() as db:
            await db.execute("UPDATE shows SET title = 'Never' WHERE id = ?", (c.a,))
            raise RuntimeError()
    assert repo._shows is None
    await _assert_cache_is_fresh(repo)


# --- what it costs -----------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_write_re_reads_only_the_titles_it_changed(repo, monkeypatch):
    c = await _library(repo)
    await repo.get_shows()
    parsed = []
    original = repo._row_to_show
    monkeypatch.setattr(repo, "_row_to_show", lambda r, *a, **k: parsed.append(r["id"]) or original(r, *a, **k))
    await repo.update_show_metadata(c.b, notes="n")
    await repo.set_state("unrelated", "x")  # no title data: nothing to read again
    parsed.clear()  # (the update itself reads the title back)
    shows = await repo.get_shows()
    assert parsed == [c.b]
    assert next(s for s in shows if s.id == c.b).notes == "n"
    parsed.clear()
    await repo.get_shows()
    assert parsed == []


@pytest.mark.asyncio
async def test_new_members_drop_the_whole_parse(repo):
    c = await _library(repo)
    await repo.get_shows()
    repo.set_household_members(["person2"])
    assert repo._shows is None
    assert next(s for s in await repo.get_shows() if s.id == c.a).household == ["person2"]


@pytest.mark.asyncio
async def test_a_bulk_write_drops_the_whole_parse(repo, monkeypatch):
    monkeypatch.setattr(repository_module, "BULK_TITLES", 1)
    c = await _library(repo)
    await repo.get_shows()
    async with repo.write() as db:
        await db.execute("UPDATE shows SET notes = 'all'")
    assert repo._shows is None
    assert {s.notes for s in await repo.get_shows()} == {"all"}
    assert c.a


@pytest.mark.asyncio
async def test_a_write_during_the_commit_is_not_served_stale(repo, monkeypatch):
    """A read that runs while a write commits (after its statements, before its commit is noted) must not keep the
    title as it was before."""
    import asyncio

    c = await _library(repo)
    await repo.get_shows()
    seen = []
    original_commit = type(await repo.get_connection()).commit

    async def slow_commit(conn):
        # another request reads while this commit is under way
        seen.append([(s.title, s.status) for s in await repo.get_shows(status=ShowStatus.HOLD)])
        await original_commit(conn)
        seen.append([(s.title, s.status) for s in await repo.get_shows(status=ShowStatus.HOLD)])

    monkeypatch.setattr(type(await repo.get_connection()), "commit", slow_commit)
    await repo.update_show_metadata(c.c, status=ShowStatus.HOLD)
    monkeypatch.undo()
    await asyncio.sleep(0)
    assert seen[0] == []  # before the commit: not in Hold yet
    # read after the commit, before write() noted it: Gamma as it is now, not the kept Gamma (Plan to Watch)
    assert seen[1] == [("Gamma", ShowStatus.HOLD)]
    assert [s.status for s in await repo.get_shows(status=ShowStatus.HOLD)] == [ShowStatus.HOLD]
    await _assert_cache_is_fresh(repo)


@pytest.mark.asyncio
async def test_a_write_between_the_refresh_and_the_query_is_not_served_stale(repo, monkeypatch):
    """get_shows brings the parse up to date, then asks for the ids: a write committed in between makes the ids newer
    than the kept titles, so that result is read directly."""
    c = await _library(repo)
    await repo.get_shows()
    original = repo._refresh_parsed

    async def refresh_then_another_write(conn):
        parsed = await original(conn)
        monkeypatch.setattr(repo, "_refresh_parsed", original)  # once
        await repo.update_show_metadata(c.c, status=ShowStatus.HOLD)
        return parsed

    monkeypatch.setattr(repo, "_refresh_parsed", refresh_then_another_write)
    shows = await repo.get_shows(status=ShowStatus.HOLD)
    assert [(s.title, s.status) for s in shows] == [("Gamma", ShowStatus.HOLD)]
    await _assert_cache_is_fresh(repo)


@pytest.mark.asyncio
async def test_a_snapshot_held_on_the_shared_reader_does_not_make_the_cache_stale(repo):
    """On the shared read connection a statement started while another request's is still being read shares that
    one's snapshot, which may predate a commit that has finished. The cache reads on its own connection: a title written
    meanwhile is not kept as it was."""
    c = await _library(repo)
    await repo.get_shows()
    shared = repo._database._reader  # the raw shared reader: a half-read result holds its snapshot open
    held = await shared.execute("SELECT id FROM shows")
    try:
        await repo.update_show_metadata(c.a, notes="after the snapshot")
        assert next(s for s in await repo.get_shows() if s.id == c.a).notes == "after the snapshot"
        assert (await repo._parsed_shows())[c.a].notes == "after the snapshot"
    finally:
        await held.close()
    await _assert_cache_is_fresh(repo)


@pytest.mark.asyncio
async def test_a_cancelled_statement_on_the_cache_connection_does_not_pin_an_old_snapshot(repo):
    """A request cancelled while its statement runs on the parsed library's own connection (the client went away, a
    timeout) must not leave a half-read cursor there whose read snapshot the next statement shares: a title written
    after it is read as committed, by the first read and the next. (Each statement runs in one call on the
    connection's thread: homeguard's ReadSession.)"""
    import asyncio
    c = await _library(repo)
    await repo.get_shows()  # the parsed library is built
    conn = await repo._cache_connection()
    task = asyncio.ensure_future(conn.execute("SELECT id FROM shows"))
    await asyncio.sleep(0)  # queued on the connection's thread
    task.cancel()
    await asyncio.sleep(0.2)  # ... and run there
    await repo.update_show_fields(c.a, {"network": "NEWNET"})
    first = {s.id: s for s in await repo.get_shows()}
    again = {s.id: s for s in await repo.get_shows()}
    assert (first[c.a].network, again[c.a].network) == ("NEWNET", "NEWNET")
    await _assert_cache_is_fresh(repo)


def test_write_methods_are_found_by_reading_the_source():
    """The finder sees methods that write (a check of _write_methods itself) and nothing that only reads."""
    found = _write_methods()
    assert {"upsert_show", "set_state", "delete_show", "set_title_ratings"} <= found
    assert not {"get_shows", "get_state", "derived", "write"} & found
