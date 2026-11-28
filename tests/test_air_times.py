"""An episode is out at the minute it airs, not at midnight (0022): the instant helper, the one "has it aired" rule in
Python and SQL, what the mappers keep, the airing list's time for upcoming episodes, the waker that recounts at the air
time, the calendar feed, and the API and tool fields. Facts from SIMKL's answers of 2026-11-26 (anime 2573730, episode
22: the episode list says 10:15 New York time, the airing list 10:26, which is what SIMKL's site shows)."""

import asyncio
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient

from penguwatch import clock
from penguwatch.drivers.base import ScheduledEpisode
from penguwatch.drivers.simkl import mapper as simkl_mapper
from penguwatch.drivers.tvmaze import mapper as tvmaze_mapper
from penguwatch.main import app
from penguwatch.mcp import protocol
from penguwatch.models import MediaType, Show, ShowStatus
from penguwatch.release import (FIRST_EPISODE_AT_SQL, FIRST_EPISODE_SQL, aired_sql, episode_aired, instant_stamp, is_out,
                                out_sql, utc_instant)
from penguwatch.sync import airwaker, enrich
from tests.simkl_helpers import simkl_engine
from penguwatch.drivers.simkl.client import SimklClient

NOW = datetime(2026, 11, 26, 15, 26, 0, tzinfo=timezone.utc)  # 10:26 in New York
AT = "2026-11-26T15:26:00Z"


@pytest.fixture(autouse=True)
def household_clock(monkeypatch):
    """New York, and a clock the test moves: `now.value`."""
    clock.configure("America/New_York")

    class Now:
        value = NOW
    monkeypatch.setattr(clock, "utc_now", lambda: Now.value)
    yield Now
    clock.configure(None)


# --- the instant ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("2026-11-27T00:26:00+09:00", "2026-11-26T15:26:00Z"),   # the calendar file's time for HK episode 22
    ("2026-11-26T10:26:00-05:00", "2026-11-26T15:26:00Z"),   # the airing list's
    ("2026-11-26T15:26:00Z", "2026-11-26T15:26:00Z"),
    ("2026-11-26T15:26:00z", "2026-11-26T15:26:00Z"),
    ("2026-11-26T15:26:00.750+00:00", "2026-11-26T15:26:00Z"),
    ("2026-12-31T23:30:00-05:00", "2027-01-01T04:30:00Z"),   # across the year
    ("2026-03-08T02:30:00+09:00", "2026-03-07T17:30:00Z"),
    ("2026-11-26", None),                                    # a date is no moment
    ("2026-11-26T10:26:00", None),                           # no offset: nothing to convert from
    ("2026-02-30T10:26:00Z", None),
    ("soon", None), ("", None), (None, None), (12, None),
])
def test_utc_instant(value, expected):
    assert utc_instant(value) == expected


# --- the rule ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("delta, aired", [(-1, False), (0, True), (1, True)])
def test_an_instant_decides_at_the_second(delta, aired):
    now = instant_stamp(NOW)
    # `delta` seconds after now the episode airs: one second before (delta -1) it has not, at the second and after it has
    air_at = instant_stamp(NOW + timedelta(seconds=-delta))
    assert episode_aired(air_at, "2026-11-26", now, "2026-11-26") is aired


def test_the_rule_by_the_minute_and_by_the_day():
    now, today = instant_stamp(NOW), "2026-11-26"
    # an instant beats the date, both ways: the date says today (aired) but the moment is in the afternoon
    assert not episode_aired("2026-11-26T20:00:00Z", "2026-11-26", now, today)
    assert episode_aired("2026-11-26T15:25:59Z", "2026-11-27", now, today)  # the date says tomorrow, the moment has passed
    # no instant: the day
    assert episode_aired(None, "2026-11-26", now, today) and episode_aired(None, "2026-11-25", now, today)
    assert not episode_aired(None, "2026-11-27", now, today)
    assert not episode_aired(None, None, now, today) and not episode_aired(None, "", now, today)


def _db(rows):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE episodes (show_id INTEGER, air_date TEXT, air_at TEXT)")
    db.executemany("INSERT INTO episodes VALUES (1, ?, ?)", rows)
    db.execute("CREATE TABLE shows (id INTEGER PRIMARY KEY, released_on TEXT, aired_episodes INTEGER, year INTEGER, "
               "watched_episodes INTEGER DEFAULT 0)")
    db.execute("INSERT INTO shows (id) VALUES (1)")
    return db


EPISODE_CASES = [
    ([("2026-11-26", "2026-11-26T15:25:59Z")], True),
    ([("2026-11-26", "2026-11-26T15:26:00Z")], True),
    ([("2026-11-26", "2026-11-26T15:26:01Z")], False),
    ([("2026-11-26", None)], True),            # only a day, and it is today
    ([("2026-11-27", None)], False),
    ([("2026-11-27", "2026-11-26T15:00:00Z")], True),
    ([("2026-11-26", "2026-11-26T23:00:00Z")], False),
    ([("2026-11-26", "2026-11-26T23:00:00Z"), ("2026-11-25", None)], True),  # another episode aired
    ([("2026-11-27", "2026-11-27T00:15:00Z"), ("2026-11-26", "2026-11-26T15:26:01Z")], False),
]


@pytest.mark.parametrize("rows, out", EPISODE_CASES)
def test_the_title_rule_python_and_sql_agree_with_instants(rows, out):
    db = _db(rows)
    today = date(2026, 11, 26)
    sql, params = out_sql(today, now=NOW)
    assert bool(db.execute(f"SELECT {sql} FROM shows s", params).fetchone()[0]) is out
    first_on = db.execute(f"SELECT {FIRST_EPISODE_SQL} FROM shows s").fetchone()[0]
    first_at = db.execute(f"SELECT {FIRST_EPISODE_AT_SQL} FROM shows s").fetchone()[0]
    assert is_out(None, first_on, 0, None, today, 0, first_at, NOW) is out
    # the per-episode condition agrees with the Python rule, row by row
    cond = aired_sql("episodes")
    for air_date, air_at in rows:
        got = db.execute(f"SELECT {cond} FROM episodes WHERE air_date = ? AND air_at IS ?", (instant_stamp(NOW), "2026-11-26", air_date, air_at)).fetchone()[0]
        assert bool(got) is episode_aired(air_at, air_date, instant_stamp(NOW), "2026-11-26")


# --- what the mappers keep -----------------------------------------------------------------------------------------

def test_simkl_episode_list_keeps_the_moment_and_the_household_day():
    eps = simkl_mapper.parse_episodes([
        {"type": "episode", "episode": 22, "date": "2026-11-27T00:15:00+09:00"},   # hk-eps.json
        {"type": "episode", "season": 29, "episode": 6, "date": "2026-11-25T22:00:00-05:00"},  # South Park
        {"type": "episode", "episode": 23, "date": "2026-12-04"}], "anime")
    assert [(e.air_date, e.air_at) for e in eps] == [("2026-11-26", "2026-11-26T15:15:00Z"),
                                                    ("2026-11-25", "2026-11-26T03:00:00Z"), ("2026-12-04", None)]


def test_the_calendar_file_gives_the_moment_and_the_household_day():
    """data.simkl.in/calendar/anime.json: 2026-11-26 samples, the same instants as /anime/airing gave for the episodes
    both had (9 of 9)."""
    items = [{"ids": {"simkl_id": 2573730}, "date": "2026-11-26T10:26:00-05:00", "episode": {"episode": 22}},
             {"ids": {"simkl_id": 5}, "date": "2026-11-27T00:26:00+09:00", "episode": {"episode": 3}}]
    entries = simkl_mapper.calendar_file_entries(items, "anime")
    assert [(e.ids["simkl"], e.number, e.air_date, e.air_at) for e in entries] == [
        (2573730, 22, "2026-11-26", "2026-11-26T15:26:00Z"), (5, 3, "2026-11-26", "2026-11-26T15:26:00Z")]


def test_a_calendar_entry_at_midnight_gives_only_the_day():
    """SIMKL writes 00:00:00 when it knows the day and not the time (airing list: "date": null for those)."""
    tv = [{"ids": {"simkl_id": 1}, "date": "2026-11-25T00:00:00-05:00", "episode": {"season": 2, "episode": 5}},
          {"ids": {"simkl_id": 2}, "date": "2026-11-25T22:00:00-05:00", "episode": {"season": 29, "episode": 6}}]
    entries = simkl_mapper.calendar_file_entries(tv, "tv")
    assert [(e.season, e.number, e.air_date, e.air_at) for e in entries] == [
        (2, 5, "2026-11-25", None), (29, 6, "2026-11-25", "2026-11-26T03:00:00Z")]
    anime = simkl_mapper.calendar_file_entries(
        [{"ids": {"simkl_id": 3}, "date": "2026-11-27T00:00:00+09:00", "episode": {"episode": 37}}], "anime")
    assert [(e.season, e.number, e.air_at) for e in anime] == [(1, 37, None)]


def test_calendar_entries_without_an_id_an_episode_or_a_date_are_skipped():
    items = [{"ids": {}, "date": "2026-11-26T10:00:00Z", "episode": {"episode": 1}},
             {"ids": {"simkl_id": 1}, "date": None, "episode": {"episode": 1}},
             {"ids": {"simkl_id": 1}, "date": "2026-11-26T10:00:00Z"},
             {"ids": {"simkl_id": 1}, "date": "2026-11-26T10:00:00Z", "episode": {"episode": "x"}},
             "junk"]
    assert simkl_mapper.calendar_file_entries(items, "tv") == []
    assert simkl_mapper.calendar_file_entries({"not": "a list"}, "tv") == []


def test_tvmaze_keeps_the_airstamp_as_the_moment():
    eps = tvmaze_mapper.parse_episodes([{"id": 1, "season": 1, "number": 1, "airdate": "2026-11-26",
                                         "airstamp": "2026-11-26T15:26:00+00:00"},
                                        {"id": 2, "season": 1, "number": 2, "airdate": "2026-12-03"}])
    assert [(e.air_date, e.air_at) for e in eps] == [("2026-11-26", "2026-11-26T15:26:00Z"), ("2026-12-03", None)]


# --- the counts move at the air time ------------------------------------------------------------------------------

async def watching(repo, eps, ids=None):
    """A watching show whose list was fetched: `eps` is [(number, air_date, air_at)]; episodes 1 is watched."""
    show_id = await repo.upsert_show(Show(title="Heavy Knight", ids=ids or {"simkl": 2573730},
                                          media_type=MediaType.ANIME, status=ShowStatus.WATCHING, year=2026))
    await repo.upsert_episode_list(show_id, [{"show_id": show_id, "ids": {}, "season": 1, "number": n, "title": f"E{n}",
                                              "air_date": d, "air_at": a} for n, d, a in eps])
    await repo.set_episodes_watched(show_id, [(1, 1)], True)
    await repo.update_show_fields(show_id, {"episodes_synced_at": "2026-11-26T14:00:00+00:00"})
    await repo.recompute_progress_from_episodes(show_id)
    return show_id


LIST = [(1, "2026-11-19", "2026-11-19T15:26:00Z"), (2, "2026-11-26", AT), (3, "2026-12-03", "2026-12-03T15:26:00Z")]


async def test_recompute_counts_an_episode_at_its_minute(repo, household_clock):
    sid = await watching(repo, LIST)
    for moment, aired, next_to_watch, next_at in [
            (NOW - timedelta(seconds=1), 1, None, AT),
            (NOW, 2, "S01E02", "2026-12-03T15:26:00Z"),
            (NOW + timedelta(seconds=1), 2, "S01E02", "2026-12-03T15:26:00Z")]:
        household_clock.value = moment
        show = await repo.recompute_progress_from_episodes(sid)
        assert (show.aired_episodes, show.next_to_watch, show.next_episode_air_at) == (aired, next_to_watch, next_at)
    assert show.next_episode_air_date == "2026-12-03"


async def test_a_date_only_episode_still_counts_from_its_day(repo, household_clock):
    sid = await watching(repo, [(1, "2026-11-19", None), (2, "2026-11-26", None), (3, "2026-12-03", None)])
    show = await repo.get_show_by_id(sid)
    assert (show.aired_episodes, show.next_episode_air_date, show.next_episode_air_at) == (2, "2026-12-03", None)


async def test_the_library_and_the_title_rule_follow_the_instant(repo, household_clock):
    sid = await repo.upsert_show(Show(title="Premiere", ids={"simkl": 9}, media_type=MediaType.ANIME, year=2026))
    await repo.upsert_episode_list(sid, [{"show_id": sid, "ids": {}, "season": 1, "number": 1, "air_date": "2026-11-26",
                                          "air_at": AT}])
    household_clock.value = NOW - timedelta(minutes=1)
    assert not (await repo.get_show_by_id(sid)).is_released
    household_clock.value = NOW
    assert (await repo.get_show_by_id(sid)).is_released


# --- the airing list's time for an upcoming episode ----------------------------------------------------------------

class FakeSchedule:
    def __init__(self, entries):
        self.entries = entries

    async def upcoming(self):
        return self.entries


@pytest.fixture
async def engine(repo, monkeypatch):
    monkeypatch.setattr(enrich, "CALL_SPACING_S", 0)
    client = SimklClient(client_id="cid", access_token="tok")
    sync = simkl_engine(client, repo)
    yield sync
    await client.aclose()


def entry(number=22, at="2026-11-26T15:26:00Z", day="2026-11-26", season=1):
    return ScheduledEpisode(media_type=None, ids={"simkl": 2573730}, season=season, number=number, air_date=day, air_at=at)


def schedule_of(sync, *entries):
    sync.schedules = [FakeSchedule(list(entries))]


HK = [(21, "2026-11-19", "2026-11-19T15:15:00Z"), (22, "2026-11-26", "2026-11-26T15:15:00Z"),
      (23, "2026-12-03", "2026-12-03T15:15:00Z")]


async def episode(repo, sid, number):
    return next(e for e in await repo.get_episodes(sid) if e.number == number)


async def test_the_airing_list_sets_the_time_of_an_upcoming_episode(repo, engine, household_clock):
    household_clock.value = NOW - timedelta(hours=5)
    sid = await watching(repo, [(1, "2026-11-01", "2026-11-01T15:00:00Z"), *HK])  # 10:15 per the episode list
    schedule_of(engine, entry())
    assert await engine.sync_upcoming_schedule() == 1
    ep = await episode(repo, sid, 22)
    assert (ep.air_at, ep.air_date) == (AT, "2026-11-26")
    show = await repo.get_show_by_id(sid)
    assert show.next_episode_air_at == AT and show.next_episode_number == 22  # the counts follow the new time


async def test_a_later_list_fetch_does_not_undo_the_airing_time_of_an_episode_that_has_not_aired(repo, engine, household_clock):
    household_clock.value = NOW - timedelta(hours=5)
    sid = await watching(repo, HK)
    schedule_of(engine, entry())
    await engine.sync_upcoming_schedule()
    await repo.upsert_episode_list(sid, [{"show_id": sid, "ids": {}, "season": 1, "number": 22, "title": "E22",
                                          "air_date": "2026-11-26", "air_at": "2026-11-26T15:15:00Z"}])
    assert (await episode(repo, sid, 22)).air_at == AT
    # the list moves it by a week: that is believed, the next airing list sets it again
    await repo.upsert_episode_list(sid, [{"show_id": sid, "ids": {}, "season": 1, "number": 22, "title": "E22",
                                          "air_date": "2026-12-03", "air_at": "2026-12-03T15:15:00Z"}])
    assert (await episode(repo, sid, 22)).air_at == "2026-12-03T15:15:00Z"
    # an episode the airing list never touched is the list's
    await repo.upsert_episode_list(sid, [{"show_id": sid, "ids": {}, "season": 1, "number": 23, "title": "E23",
                                          "air_date": "2026-12-03", "air_at": "2026-12-03T15:20:00Z"}])
    assert (await episode(repo, sid, 23)).air_at == "2026-12-03T15:20:00Z"


async def test_an_episode_that_has_aired_keeps_its_time(repo, engine, household_clock):
    sid = await watching(repo, HK)  # now is 10:26: 22 aired at 10:15
    schedule_of(engine, entry(21, "2026-11-19T15:30:00Z", "2026-11-19"), entry(22))
    assert await engine.sync_upcoming_schedule() == 0
    assert (await episode(repo, sid, 22)).air_at == "2026-11-26T15:15:00Z"


async def test_the_two_day_guard_stops_a_numbering_mismatch(repo, engine, household_clock):
    household_clock.value = NOW - timedelta(hours=5)
    sid = await watching(repo, HK)
    schedule_of(engine, entry(23, "2026-12-09T15:26:00Z", "2026-12-09"),   # a week off: not this episode
                entry(23, "2026-12-05T15:26:00Z", "2026-12-05"))           # two days off: this one
    await engine.sync_upcoming_schedule()
    ep = await episode(repo, sid, 23)
    assert (ep.air_at, ep.air_date) == ("2026-12-05T15:26:00Z", "2026-12-05")
    schedule_of(engine, entry(23, "2026-12-06T15:26:00Z", "2026-12-06"))   # three days off from the stored 5th? no: 3 from the 3rd
    assert await engine.sync_upcoming_schedule() == 1                      # (the stored day is now the 5th: one day off)
    schedule_of(engine, entry(23, "2026-12-20T15:26:00Z", "2026-12-20"), entry(99, AT))
    assert await engine.sync_upcoming_schedule() == 0                      # far off, and no such episode


async def test_a_date_only_entry_does_not_replace_a_time(repo, engine, household_clock):
    household_clock.value = NOW - timedelta(hours=5)
    sid = await watching(repo, HK)
    schedule_of(engine, entry(22, None, "2026-11-26"))
    assert await engine.sync_upcoming_schedule() == 0
    assert (await episode(repo, sid, 22)).air_at == "2026-11-26T15:15:00Z"


async def test_a_title_without_a_list_gets_the_entry_as_its_next_episode_with_the_time(repo, engine, household_clock):
    household_clock.value = NOW - timedelta(hours=5)
    sid = await repo.upsert_show(Show(title="New", ids={"simkl": 2573730}, media_type=MediaType.ANIME,
                                      status=ShowStatus.WATCHING))
    schedule_of(engine, entry())
    await engine.sync_upcoming_schedule()
    show = await repo.get_show_by_id(sid)
    assert (show.next_episode_air_date, show.next_episode_air_at) == ("2026-11-26", AT)
    assert (await episode(repo, sid, 22)).air_at == AT


async def test_a_sync_recounts_a_show_whose_next_episode_time_has_come(repo, engine, household_clock):
    household_clock.value = NOW - timedelta(minutes=30)
    sid = await watching(repo, LIST)
    engine._refresh_show_episodes = lambda show: asyncio.sleep(0, True)
    assert (await repo.get_show_by_id(sid)).aired_episodes == 1
    household_clock.value = NOW
    await engine.refresh_episode_lists()
    assert (await repo.get_show_by_id(sid)).aired_episodes == 2


# --- the waker -----------------------------------------------------------------------------------------------------

def test_wait_seconds_is_bounded():
    assert airwaker.wait_seconds(None, NOW) == airwaker.CAP_S
    assert airwaker.wait_seconds(NOW + timedelta(seconds=90), NOW) == 91
    assert airwaker.wait_seconds(NOW + timedelta(days=3), NOW) == airwaker.CAP_S
    assert airwaker.wait_seconds(NOW - timedelta(hours=1), NOW) == airwaker.MIN_SLEEP_S


async def test_the_waker_step_recounts_the_due_shows_and_says_when_to_wake_next(repo, household_clock):
    household_clock.value = NOW - timedelta(minutes=10)
    sid = await watching(repo, LIST)
    assert await airwaker.air_wake_step(repo) == 601  # ten minutes and a second
    household_clock.value = NOW
    assert (await repo.get_show_by_id(sid)).aired_episodes == 1  # nothing has moved yet
    wait = await airwaker.air_wake_step(repo)
    show = await repo.get_show_by_id(sid)
    assert show.aired_episodes == 2 and show.next_to_watch == "S01E02"
    assert wait == airwaker.CAP_S  # the next one is a week away: the cap
    assert await repo.recompute_due_shows() == []


async def test_a_date_only_next_episode_wakes_the_waker_at_the_start_of_its_day(repo, household_clock):
    await watching(repo, [(1, "2026-11-19", None), (2, "2026-11-27", None)])
    moment = await repo.next_air_moment()
    assert moment == datetime(2026, 11, 27, 5, 0, tzinfo=timezone.utc)  # midnight in New York


async def test_the_waker_fires_recounts_rearms_and_stops_at_shutdown(repo, household_clock, monkeypatch):
    """With a real clock the episode airs three seconds from now: the loop wakes at it and recounts, then it waits for the
    next one (a week away) and is cancelled cleanly."""
    monkeypatch.setattr(clock, "utc_now", lambda: datetime.now(timezone.utc))  # the clock runs
    real = datetime.now(timezone.utc)
    soon = instant_stamp(real + timedelta(seconds=3))
    sid = await watching(repo, [(1, "2026-01-01", "2026-01-01T00:00:00Z"), (2, "2026-11-26", soon),
                                (3, "2099-01-01", "2099-01-01T00:00:00Z")])
    task = asyncio.create_task(airwaker.air_waker(repo))
    await asyncio.sleep(0.5)
    assert (await repo.get_show_by_id(sid)).aired_episodes == 1
    for _ in range(100):
        await asyncio.sleep(0.1)
        if (await repo.get_show_by_id(sid)).aired_episodes == 2:
            break
    assert (await repo.get_show_by_id(sid)).aired_episodes == 2
    assert not task.done()  # re-armed for the next one
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_the_waker_is_a_task_of_the_sync_worker_component(monkeypatch):
    import types
    from penguwatch.sync import worker
    started = []

    async def fake_waker(repo):
        started.append(repo)

    async def fake_worker(engine, **_):
        pass

    tasks = []
    library = types.SimpleNamespace(name="local", idle_after_hours=12)
    ctx = types.SimpleNamespace(
        sync=types.SimpleNamespace(library=library, kick=asyncio.Event()), repository=object(), settings=None,
        config=types.SimpleNamespace(driver_options=lambda name: None),
        spawn=lambda coro: tasks.append(asyncio.ensure_future(coro)))
    monkeypatch.setattr(worker, "air_waker", fake_waker)
    monkeypatch.setattr(worker, "sync_worker", fake_worker)
    component = await worker.register(ctx)
    await component.start()
    await asyncio.gather(*tasks)
    assert started == [ctx.repository]  # the air-time waker runs beside the sync worker


# --- the calendar feed, the API and the tools ---------------------------------------------------------------------

async def feed(container):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        return (await ac.get("/api/calendar.ics")).text


async def test_the_feed_has_a_timed_event_when_the_time_is_known_else_an_all_day_one(container):
    repo = container.repository
    a = await repo.upsert_show(Show(title="Timed", status=ShowStatus.WATCHING, runtime_minutes=24))
    b = await repo.upsert_show(Show(title="Day Only", status=ShowStatus.WATCHING))
    c = await repo.upsert_show(Show(title="Timed No Runtime", status=ShowStatus.WATCHING))
    await repo.upsert_episode_list(a, [{"season": 1, "number": 2, "air_date": "2026-11-26", "air_at": AT}])
    await repo.upsert_episode_list(b, [{"season": 1, "number": 4, "air_date": "2026-11-27"}])
    await repo.upsert_episode_list(c, [{"season": 2, "number": 1, "air_date": "2026-11-26", "air_at": "2026-11-26T20:00:00Z"}])
    async with repo.write() as db:
        await db.execute("UPDATE shows SET runtime_minutes = NULL WHERE id = ?", (c,))
    text = await feed(container)
    events = {e.split("SUMMARY:")[1].split("\r\n")[0]: e for e in text.split("BEGIN:VEVENT\r\n")[1:]}
    timed = events["Timed S01E02"]
    assert "DTSTART:20261126T152600Z" in timed and "DTEND:20261126T155000Z" in timed  # 24 minutes
    assert f"UID:wt-{a}-1-2@penguwatch" in timed and "VALUE=DATE" not in timed
    assert "DTSTART;VALUE=DATE:20261127" in events["Day Only S01E04"] and "DTEND;VALUE=DATE:20261128" in events["Day Only S01E04"]
    assert "DTEND:20261126T203000Z" in events["Timed No Runtime S02E01"]  # 30 minutes when the runtime is unknown


async def test_the_schedule_is_ordered_by_time_within_a_day_and_untimed_come_last(container):
    repo = container.repository
    ids = {}
    for name, at, day in [("Late", "2026-11-27T02:00:00Z", "2026-11-26"), ("Untimed", None, "2026-11-26"),
                          ("Early", "2026-11-26T14:00:00Z", "2026-11-26"), ("Tomorrow", None, "2026-11-27")]:
        ids[name] = await repo.upsert_show(Show(title=name, status=ShowStatus.WATCHING))
        await repo.upsert_episode_list(ids[name], [{"season": 1, "number": 1, "air_date": day, "air_at": at}])
    rows = await repo.get_upcoming_schedule(days_ahead=5)
    assert [r["title"] for r in rows] == ["Early", "Late", "Untimed", "Tomorrow"]
    assert rows[0]["next_episode_air_at"] == "2026-11-26T14:00:00Z"


async def test_the_api_carries_the_instant(container, household_clock):
    repo = container.repository
    sid = await watching(repo, LIST)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        show = (await ac.get(f"/api/shows/{sid}")).json()
        eps = (await ac.get(f"/api/shows/{sid}/episodes")).json()
        up = (await ac.get("/api/up-next")).json()
    assert show["next_episode_air_at"] == "2026-12-03T15:26:00Z"
    by_number = {e["number"]: e for s in eps["seasons"] for e in s["episodes"]}
    assert by_number[2]["air_at"] == AT and by_number[2]["aired"] is True and by_number[3]["aired"] is False
    assert up[0]["up_next"]["air_at"] == AT and up[0]["next_episode_air_at"] == "2026-12-03T15:26:00Z"
    household_clock.value = NOW - timedelta(seconds=1)  # one second before it airs
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        eps = (await ac.get(f"/api/shows/{sid}/episodes")).json()
    assert {e["number"]: e["aired"] for s in eps["seasons"] for e in s["episodes"]}[2] is False


async def test_the_tools_carry_the_instant_in_the_household_zone(container, household_clock):
    container.config.mcp.enabled = True
    await watching(container.repository, LIST)
    async with container.repository.write() as db:
        await db.execute("UPDATE shows SET service_id = NULL")

    async def data(name, arguments=None):
        reply = await protocol.handle(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": name, "arguments": arguments or {}}}).encode(), container)
        assert not reply.body["result"]["isError"], reply.body
        return reply.body["result"]["structuredContent"]

    up = (await data("up_next"))["up_next"][0]
    assert up["next_to_watch"]["air_at"] == "2026-11-26T10:26:00-05:00"
    assert up["next_new_episode"]["air_at"] == "2026-12-03T10:26:00-05:00"
    episode_row = next(e for e in (await data("schedule", {"days_ahead": 10}))["episodes"] if e["episode"] == 3)
    assert episode_row["air_at"] == "2026-12-03T10:26:00-05:00" and episode_row["air"] == "2026-12-03"
    title = await data("title", {"name": "Heavy Knight"})
    assert title["next_new_episode"]["air_at"] == "2026-12-03T10:26:00-05:00"
