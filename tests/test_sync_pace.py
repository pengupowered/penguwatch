"""Sync pace and efficiency: the "How aggressive" presets, the refresh ages, the calendar files (conditional requests,
max-age), the calendar flagging a title's episode list, and the per-title upkeep outside the sync lock."""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from penguwatch import clock
from penguwatch.api.deps import AppContainer, install
from penguwatch.config import AppConfig, DriversConfig
from penguwatch.db.repository import DatabaseRepository
from penguwatch.drivers.base import ScheduledEpisode
from penguwatch.drivers.simkl import mapper as simkl_mapper
from penguwatch.drivers.simkl.client import SIMKL_DATA_URL, SimklClient, SimklError, SimklReplyTooLarge, max_age
from penguwatch.drivers.simkl.options import SimklOptions
from penguwatch.main import app, security_config
from penguwatch.models import MediaType, Show, ShowStatus
from penguwatch.optimizer.engine import SubscriptionOptimizer
from penguwatch.sync import enrich
from penguwatch.pace import NORMAL, PRESETS, jitter, pace_from_options
from tests.local_helpers import local_drivers, local_engine

NOW = datetime(2026, 11, 26, 16, 0, tzinfo=timezone.utc)


@pytest.fixture
def now(monkeypatch):
    """The app's clock, which the test holds at NOW (`now.value` moves it)."""
    class Now:
        value = NOW
    monkeypatch.setattr(clock, "utc_now", lambda: Now.value)
    return Now


@pytest.fixture
def no_spacing(monkeypatch):
    monkeypatch.setattr(enrich, "CALL_SPACING_S", 0)


@pytest.fixture
async def env(make_sync_env, now):
    options = SimklOptions()
    repo, client, sync = await make_sync_env("pace.db", [], options=options)
    sync.options = options
    return repo, client, sync


def ago(days=0, hours=0):
    return (NOW - timedelta(days=days, hours=hours)).isoformat()


async def add(repo, simkl_id, media=MediaType.SHOW, status=ShowStatus.WATCHING, ended=False, enriched=None,
              listed=None, title=None):
    """A title whose details were read `enriched` ago and whose list was fetched `listed` ago (a timedelta, or None)."""
    sid = await repo.upsert_show(Show(title=title or f"T{simkl_id}", ids={"simkl": simkl_id}, media_type=media,
                                      status=status, year=2020))
    fields = {"is_ended": 1 if ended else 0, "released_on": "2020-01-01",
              "enriched_at": (NOW - enriched).isoformat() if enriched is not None else None,
              "episodes_synced_at": (NOW - listed).isoformat() if listed is not None else None}
    await repo.update_show_fields(sid, fields)
    await repo.update_show_titles(sid, None, [])  # alternative titles read: not a backfill target
    return sid


async def due_details(sync):
    return {s.id for s in await sync._background_targets(10_000, {})}


async def due_lists(sync):
    """The titles whose episode list the next pass fetches (the fetch itself is not made)."""
    fetched = []

    async def fake(show):
        fetched.append(show.id)
        return True

    sync._refresh_show_episodes = fake
    await sync.refresh_episode_lists(limit=10_000)
    return set(fetched)


# --- the presets ------------------------------------------------------------------------------------------------------

def test_normal_is_the_pace_the_app_always_had():
    """Today's numbers: 0.5 s between requests, 25 titles a pass (details, lists), 80 / 500 after a pull, today's ages."""
    assert enrich.CALL_SPACING_S == 0.5
    assert NORMAL is PRESETS["normal"]
    assert (NORMAL.pause_seconds(enrich.CALL_SPACING_S), NORMAL.details_per_pass, NORMAL.lists_per_pass,
            NORMAL.new_titles_delta, NORMAL.new_titles_full, NORMAL.age_percent) == (0.5, 25, 25, 80, 500, 100)
    assert pace_from_options(SimklOptions()) is NORMAL
    assert SimklOptions().sync_pace == "normal"


def test_the_other_presets_are_the_documented_rows():
    rows = {name: (p.pause_seconds(0.5), p.details_per_pass, p.lists_per_pass, p.new_titles_delta, p.new_titles_full,
                   p.age_percent) for name, p in PRESETS.items()}
    assert rows == {"gentle": (1.0, 10, 10, 40, 250, 200), "normal": (0.5, 25, 25, 80, 500, 100),
                    "fast": (0.2, 60, 60, 120, 800, 50)}
    assert PRESETS["fast"].age(20) == 10 and PRESETS["gentle"].age(20) == 40


@pytest.mark.parametrize("option, value, attr, expected", [
    ("call_pause_seconds", 0.1, "pause_override_s", 0.1), ("details_per_pass", 7, "details_per_pass", 7),
    ("episode_lists_per_pass", 9, "lists_per_pass", 9), ("refresh_age_percent", 300, "age_percent", 300)])
def test_a_single_number_wins_over_the_preset(option, value, attr, expected):
    pace = pace_from_options(SimklOptions(sync_pace="fast", **{option: value}))
    assert getattr(pace, attr) == expected
    other = [p for p in ("details_per_pass", "lists_per_pass", "age_percent") if p != attr]
    assert all(getattr(pace, p) == getattr(PRESETS["fast"], p) for p in other)  # the rest is the preset's
    assert pace_from_options(SimklOptions(sync_pace="fast", **{option: None})) is PRESETS["fast"]  # empty: the preset's


@pytest.mark.parametrize("bad", [{"sync_pace": "reckless"}, {"call_pause_seconds": 0.01}, {"call_pause_seconds": 11},
                                 {"details_per_pass": 0}, {"episode_lists_per_pass": 501}, {"refresh_age_percent": 9}])
def test_the_options_refuse_nonsense(bad):
    with pytest.raises(ValueError):
        SimklOptions(**bad)


async def test_the_engine_reads_the_live_options_on_every_pass(env, no_spacing):
    repo, client, sync = env
    assert sync.pace is NORMAL
    sync.service.options.sync_pace = "gentle"  # what the Settings page does to the live options object
    assert sync.pace is PRESETS["gentle"]
    sync.service.options.details_per_pass = 3
    assert sync.pace.details_per_pass == 3 and sync.pace.age_percent == 200


async def test_the_pause_between_requests_is_the_presets(env, monkeypatch):
    repo, client, sync = env
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(enrich.asyncio, "sleep", fake_sleep)
    ids = [await add(repo, 100 + i, enriched=timedelta(days=60)) for i in range(3)]

    async def details(media, simkl_id):
        return {"title": "x"}

    client.get_details = details  # answers: a failed attempt would back the title off for a day
    for name, expected in (("gentle", 1.0), ("normal", 0.5), ("fast", 0.2)):
        sync.service.options.sync_pace = name
        slept.clear()
        for sid in ids:
            await repo.update_show_fields(sid, {"enriched_at": ago(days=60)})
        await sync.enrich_titles(limit=3)
        assert [x for x in slept if x] == [expected] * 2, name
    sync.service.options.call_pause_seconds = 0.05
    slept.clear()
    for sid in ids:
        await repo.update_show_fields(sid, {"enriched_at": ago(days=60)})
    await sync.enrich_titles(limit=3)
    assert [x for x in slept if x] == [0.05] * 2


async def test_the_pass_size_is_the_presets(env, no_spacing):
    repo, client, sync = env
    ids = [await add(repo, 1000 + i, enriched=timedelta(days=60), listed=timedelta(days=60)) for i in range(70)]

    async def details(media, simkl_id):
        return {"title": "x"}

    client.get_details = details
    sync._refresh_show_episodes = lambda show: asyncio.sleep(0, result=True)
    for name, n in (("gentle", 10), ("normal", 25), ("fast", 60)):
        sync.service.options.sync_pace = name
        for sid in ids:  # everything due again
            await repo.update_show_fields(sid, {"enriched_at": ago(days=90), "episodes_synced_at": ago(days=90)})
        assert await sync.enrich_titles() == n, name
        assert await sync.refresh_episode_lists() == n, name
    sync.service.options.details_per_pass = 4
    sync.service.options.episode_lists_per_pass = 5
    for sid in ids:
        await repo.update_show_fields(sid, {"enriched_at": ago(days=90), "episodes_synced_at": ago(days=90)})
    assert await sync.enrich_titles() == 4 and await sync.refresh_episode_lists() == 5


# --- how old details may get ------------------------------------------------------------------------------------------

async def test_details_ages_by_kind_of_title(env):
    repo, client, sync = env
    running = await add(repo, 1, enriched=timedelta(days=17))
    ended_hold = await add(repo, 2, status=ShowStatus.HOLD, ended=True, enriched=timedelta(days=17))
    movie = await add(repo, 3, media=MediaType.MOVIE, status=ShowStatus.COMPLETED, ended=True, enriched=timedelta(days=17))
    done_anime = await add(repo, 4, media=MediaType.ANIME, status=ShowStatus.COMPLETED, ended=True,
                           enriched=timedelta(days=17))
    done_show = await add(repo, 5, status=ShowStatus.COMPLETED, ended=True, enriched=timedelta(days=17))
    # 17 days: past 14 days with the jitter (at most 16.8); under the 30 and 90 days
    assert await due_details(sync) == {running, done_anime}  # a completed anime keeps 14 days: its sequels come with it
    for sid in (running, ended_hold, movie, done_anime, done_show):
        await repo.update_show_fields(sid, {"enriched_at": ago(days=37)})
    assert await due_details(sync) == {running, ended_hold, done_anime, done_show}  # 37 days: not the movie yet
    for sid in (movie,):
        await repo.update_show_fields(sid, {"enriched_at": ago(days=109)})
    assert movie in await due_details(sync)


async def test_details_ages_follow_the_preset(env):
    repo, client, sync = env
    a = await add(repo, 1, enriched=timedelta(days=17))
    assert await due_details(sync) == {a}
    sync.service.options.sync_pace = "gentle"  # twice as old: 28 to 33.6 days
    assert await due_details(sync) == set()
    await repo.update_show_fields(a, {"enriched_at": ago(days=34)})
    assert await due_details(sync) == {a}
    sync.service.options.sync_pace = "fast"  # half: 7 to 8.4 days
    await repo.update_show_fields(a, {"enriched_at": ago(days=9)})
    assert await due_details(sync) == {a}


async def test_titles_stamped_in_the_same_minute_do_not_fall_due_on_the_same_day(env):
    repo, client, sync = env
    ids = [await add(repo, 5000 + i, enriched=timedelta(days=15)) for i in range(100)]
    some = await due_details(sync)
    assert 0 < len(some) < 100  # the 12-08 wave: day 14 to 16.8, not all at once
    assert await due_details(sync) == some  # fixed per title: the same on every pass
    for sid in ids:
        await repo.update_show_fields(sid, {"enriched_at": ago(days=17)})
    assert await due_details(sync) == set(ids)
    assert 0 <= jitter(7) < 1 and jitter(7) == jitter(7)


async def test_a_touched_title_without_a_network_is_not_asked_again_at_once(env, no_spacing):
    repo, client, sync = env
    asked = []

    async def details(media, simkl_id):
        asked.append(simkl_id)
        return {"title": "x"}

    client.get_details = details
    movie = await add(repo, 1, media=MediaType.MOVIE, status=ShowStatus.COMPLETED, enriched=timedelta(hours=2))
    anime = await add(repo, 2, media=MediaType.ANIME, enriched=timedelta(hours=2))
    anime_old = await add(repo, 3, media=MediaType.ANIME, enriched=timedelta(days=2))
    fresh = await add(repo, 4, enriched=None)
    assert await sync.enrich_titles([movie, anime, anime_old, fresh]) == 2  # never read, and over a day without a network
    assert sorted(asked) == [3, 4]
    movie_old = await add(repo, 5, media=MediaType.MOVIE, status=ShowStatus.COMPLETED, enriched=timedelta(days=200))
    assert await sync.enrich_titles([movie_old]) == 0  # a movie never has a network: it is not a reason to ask


async def test_one_details_call_covers_the_sequels_and_the_old_pass_is_gone(env):
    repo, client, sync = env
    assert not hasattr(sync, "refresh_sequels")


# --- how old an episode list may get ------------------------------------------------------------------------------------

async def test_episode_list_ages_by_status_and_ended(env):
    repo, client, sync = env
    hold_ended = await add(repo, 1, status=ShowStatus.HOLD, ended=True, listed=timedelta(days=4))
    hold_running = await add(repo, 2, status=ShowStatus.HOLD, listed=timedelta(days=2, hours=20))
    plan_running = await add(repo, 3, status=ShowStatus.PLANTOWATCH, listed=timedelta(days=3, hours=15))
    plan_ended = await add(repo, 4, status=ShowStatus.PLANTOWATCH, ended=True, listed=timedelta(days=3, hours=15))
    done_running = await add(repo, 5, status=ShowStatus.COMPLETED, listed=timedelta(days=4, hours=20))
    done_ended = await add(repo, 6, status=ShowStatus.COMPLETED, ended=True, listed=timedelta(days=200))
    done_new = await add(repo, 7, status=ShowStatus.PLANTOWATCH, ended=True, listed=None)  # never fetched
    assert await due_lists(sync) == {plan_running, done_running, done_new}  # 3 d (to 3.6) and 4 d (to 4.8)
    for sid in (hold_ended, plan_ended):
        await repo.update_show_fields(sid, {"episodes_synced_at": ago(days=37)})  # past 30 d with jitter (to 36)
    assert hold_ended in await due_lists(sync) and plan_ended in await due_lists(sync)
    assert done_ended not in await due_lists(sync) and hold_running not in await due_lists(sync)


async def test_a_watched_list_is_polled_every_20_hours_until_the_calendar_covers_it(env, now):
    repo, client, sync = env
    watching = await add(repo, 1, status=ShowStatus.WATCHING, listed=timedelta(hours=25))
    assert await due_lists(sync) == {watching}  # 20 h (to 24 with the jitter)
    await repo.set_state(enrich.STATE_CALENDAR_AT, ago(hours=2))  # the calendar files were read two hours ago
    assert await due_lists(sync) == set()
    await repo.update_show_fields(watching, {"episodes_synced_at": ago(days=4)})
    assert await due_lists(sync) == {watching}  # the fallback: 3 days (to 3.6)
    await repo.update_show_fields(watching, {"episodes_synced_at": ago(hours=25)})
    await repo.set_state(enrich.STATE_CALENDAR_AT, ago(days=2))  # not read for two days: it covers nothing
    assert await due_lists(sync) == {watching}


async def test_an_episode_list_follows_the_preset(env):
    repo, client, sync = env
    plan = await add(repo, 1, status=ShowStatus.PLANTOWATCH, listed=timedelta(days=4))
    assert await due_lists(sync) == {plan}
    sync.service.options.sync_pace = "gentle"  # 6 to 7.2 days
    assert await due_lists(sync) == set()


# --- the calendar flags a title ---------------------------------------------------------------------------------------

class Calendar:
    calendar_driven = True
    complete = True

    def __init__(self, entries):
        self.entries = entries

    async def upcoming(self):
        return self.entries


def entry(sid, season, number, day, at=None):
    return ScheduledEpisode(media_type=None, ids={"simkl": sid}, season=season, number=number, air_date=day, air_at=at)


async def with_list(repo, sid):
    """A watched show with a stored list: 1 aired, 2 airs 2026-12-03 20:00 UTC."""
    show_id = await add(repo, sid, status=ShowStatus.WATCHING, listed=timedelta(hours=1))
    await repo.upsert_episode_list(show_id, [
        {"show_id": show_id, "ids": {}, "season": 1, "number": 1, "air_date": "2026-11-19", "air_at": "2026-11-20T01:00:00Z"},
        {"show_id": show_id, "ids": {}, "season": 1, "number": 2, "air_date": "2026-12-03", "air_at": "2026-12-04T01:00:00Z"}])
    return show_id


async def test_an_episode_the_list_lacks_flags_the_title_once(env):
    repo, client, sync = env
    sid = await with_list(repo, 10)
    sync.schedules = [Calendar([entry(10, 1, 3, "2026-12-10", "2026-12-11T01:00:00Z")])]
    await sync.sync_upcoming_schedule()
    assert await sync._load_refetch() == {sid}
    assert await repo.get_state(enrich.STATE_CALENDAR_AT)
    await sync._store_refetch(set())  # a list was fetched, and it still lacks episode 3
    await sync.sync_upcoming_schedule()
    assert await sync._load_refetch() == set()  # the same thing is not asked for again and again
    sync.schedules = [Calendar([entry(10, 1, 4, "2026-12-17", "2026-12-18T01:00:00Z")])]
    await sync.sync_upcoming_schedule()
    assert await sync._load_refetch() == {sid}  # something else is new


async def test_a_flagged_title_is_fetched_whatever_its_age_and_the_flag_goes_with_the_fetch(env, no_spacing):
    repo, client, sync = env
    sid = await with_list(repo, 10)
    assert await due_lists(sync) == set()  # fetched an hour ago
    await sync._store_refetch({sid})
    assert await due_lists(sync) == {sid}

    async def episodes(media, simkl_id):
        return [{"type": "episode", "season": 1, "episode": 3, "date": "2026-12-10T20:00:00Z"}]

    client.get_episodes = episodes
    sync._refresh_show_episodes = type(sync)._refresh_show_episodes.__get__(sync)  # the real one again
    assert await sync.refresh_episode_lists() == 1
    assert await sync._load_refetch() == set()


async def test_a_matching_entry_flags_nothing_and_a_moved_one_does(env):
    repo, client, sync = env
    sid = await with_list(repo, 10)
    same = entry(10, 1, 2, "2026-12-03", "2026-12-04T01:00:00Z")
    sync.schedules = [Calendar([same])]
    await sync.sync_upcoming_schedule()
    assert await sync._load_refetch() == set()
    sync.schedules = [Calendar([entry(10, 1, 2, "2026-12-03", "2026-12-04T01:30:00Z")])]  # a sharper time: set, no fetch
    await sync.sync_upcoming_schedule()
    assert await sync._load_refetch() == set()
    assert [e.air_at for e in await repo.get_episodes(sid) if e.number == 2] == ["2026-12-04T01:30:00Z"]
    sync.schedules = [Calendar([entry(10, 1, 2, "2026-12-10", "2026-12-11T01:30:00Z")])]  # a week later: the list is wrong
    await sync.sync_upcoming_schedule()
    assert await sync._load_refetch() == {sid}


async def test_a_day_only_entry_the_list_agrees_with_flags_nothing_and_an_aired_episode_is_left_alone(env):
    repo, client, sync = env
    sid = await with_list(repo, 10)
    sync.schedules = [Calendar([entry(10, 1, 2, "2026-12-03"), entry(10, 1, 1, "2026-11-05")])]
    await sync.sync_upcoming_schedule()
    assert await sync._load_refetch() == set()
    sync.schedules = [Calendar([entry(10, 1, 2, "2026-12-09")])]
    await sync.sync_upcoming_schedule()
    assert await sync._load_refetch() == {sid}


async def test_the_calendar_covers_the_lists_only_when_every_schedule_read_everything(env):
    repo, client, sync = env
    calendar = Calendar([])
    calendar.complete = False  # one of the two files failed
    sync.schedules = [calendar]
    await sync.sync_upcoming_schedule()
    assert await repo.get_state(enrich.STATE_CALENDAR_AT) is None
    calendar.complete = True
    other = type("Other", (), {"upcoming": calendar.upcoming})()  # a schedule that is not the calendar
    sync.schedules = [calendar, other]
    await sync.sync_upcoming_schedule()
    assert await repo.get_state(enrich.STATE_CALENDAR_AT) is None
    sync.schedules = [calendar]
    await sync.sync_upcoming_schedule()
    assert await repo.get_state(enrich.STATE_CALENDAR_AT)


# --- the calendar files: conditional requests and max-age ---------------------------------------------------------------

TV_URL = f"{SIMKL_DATA_URL}/calendar/tv.json"
FILE = [{"ids": {"simkl_id": 7}, "date": "2026-12-03T20:00:00-05:00", "episode": {"season": 2, "episode": 4}}]


def serve(requests, etag='W/"abc"', cache="max-age=18000", body=None):
    """A route handler: 200 with an ETag, or 304 when the request names that ETag."""
    def handler(request):
        requests.append(request)
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"etag": etag, "cache-control": cache})
        return httpx.Response(200, json=body if body is not None else FILE,
                              headers={"etag": etag, "cache-control": cache, "last-modified": "Thu, 26 Nov 2026 05:12:22 GMT"})
    return handler


def entries_of(media="tv"):
    return lambda data: simkl_mapper.calendar_file_entries(data, media)


@respx.mock
async def test_a_calendar_file_is_not_asked_for_again_within_its_max_age():
    requests = []
    respx.get(TV_URL).mock(side_effect=serve(requests))
    client = SimklClient(client_id="cid", access_token="tok")
    try:
        first = await client.get_calendar_file("tv", entries_of())
        assert [(e.ids["simkl"], e.season, e.number, e.air_at) for e in first] == [(7, 2, 4, "2026-12-04T01:00:00Z")]
        assert await client.get_calendar_file("tv", entries_of()) is first
        assert len(requests) == 1  # max-age=18000: nothing was sent
    finally:
        await client.aclose()


@respx.mock
async def test_after_max_age_the_request_is_conditional_and_a_304_keeps_the_stored_result():
    requests = []
    respx.get(TV_URL).mock(side_effect=serve(requests))
    client = SimklClient(client_id="cid", access_token="tok")
    parsed = []

    def parse(data):
        parsed.append(1)
        return entries_of()(data)

    try:
        first = await client.get_calendar_file("tv", parse)
        client._files[TV_URL].fresh_until = 0  # the max-age has run out
        again = await client.get_calendar_file("tv", parse)
        assert len(requests) == 2
        assert requests[1].headers["if-none-match"] == 'W/"abc"'
        assert requests[1].headers["if-modified-since"] == "Thu, 26 Nov 2026 05:12:22 GMT"
        assert "authorization" not in requests[1].headers  # a public file: no token
        assert again is first and len(parsed) == 1  # the 304 kept what was made of the file: nothing parsed again
        assert client._files[TV_URL].fresh_until > 0  # and it is fresh for another max-age
        await client.get_calendar_file("tv", parse)
        assert len(requests) == 2
    finally:
        await client.aclose()


@respx.mock
async def test_a_changed_file_replaces_the_stored_result():
    requests = []
    body = {"v": FILE}
    respx.get(TV_URL).mock(side_effect=lambda r: (requests.append(r), httpx.Response(
        200, json=body["v"], headers={"etag": f'W/"{len(requests)}"', "cache-control": "max-age=10"}))[1])
    client = SimklClient(client_id="cid", access_token="tok")
    try:
        assert len(await client.get_calendar_file("tv", entries_of())) == 1
        body["v"] = FILE + [{"ids": {"simkl_id": 8}, "date": "2026-12-04T20:00:00-05:00", "episode": {"season": 1, "episode": 1}}]
        client._files[TV_URL].fresh_until = 0
        assert len(await client.get_calendar_file("tv", entries_of())) == 2
        assert requests[1].headers["if-none-match"] == 'W/"1"'
    finally:
        await client.aclose()


@respx.mock
async def test_a_file_without_a_max_age_is_asked_for_every_time_but_conditionally():
    requests = []
    respx.get(TV_URL).mock(side_effect=serve(requests, cache="no-cache"))
    client = SimklClient(client_id="cid", access_token="tok")
    try:
        first = await client.get_calendar_file("tv", entries_of())
        assert await client.get_calendar_file("tv", entries_of()) is first
        assert len(requests) == 2 and requests[1].headers["if-none-match"] == 'W/"abc"'
    finally:
        await client.aclose()


def test_max_age_reads_the_cache_control_header():
    assert max_age("max-age=18000") == 18000 and max_age("public, max-age=60, immutable") == 60
    assert max_age(None) == 0 and max_age("no-store, max-age=60") == 0 and max_age("no-cache") == 0
    assert max_age("max-age=99999999") == 86400 and max_age("max-age=abc") == 0


@respx.mock
async def test_a_failed_refresh_raises_and_keeps_the_stored_copy():
    state = {"fail": False}
    requests = []
    ok = serve(requests, etag='W/"x"')
    respx.get(TV_URL).mock(side_effect=lambda r: httpx.Response(503) if state["fail"] else ok(r))
    client = SimklClient(client_id="cid", access_token="tok")
    client.retry_base_delay = 0
    try:
        first = await client.get_calendar_file("tv", entries_of())
        client._files[TV_URL].fresh_until = 0
        state["fail"] = True
        with pytest.raises(SimklError):
            await client.get_calendar_file("tv", entries_of())
        state["fail"] = False
        assert await client.get_calendar_file("tv", entries_of()) is first  # the 304 to its If-None-Match
    finally:
        await client.aclose()


@respx.mock
async def test_the_trending_files_use_the_same_stored_copy():
    requests = []
    url = f"{SIMKL_DATA_URL}/discover/trending/tv/week_100.json"
    respx.get(url).mock(side_effect=serve(requests, body=[{"title": "a", "ids": {"simkl_id": 1}}]))
    client = SimklClient(client_id="cid", access_token="tok")
    try:
        assert await client.get_trending("tv", "week", size=100) == [{"title": "a", "ids": {"simkl_id": 1}}]
        assert await client.get_trending("tv", "week", size=100) == [{"title": "a", "ids": {"simkl_id": 1}}]
        assert len(requests) == 1
    finally:
        await client.aclose()


@pytest.fixture(autouse=False)
def clean_too_large():
    from penguwatch.observability import metrics
    metrics.too_large.clear()
    yield
    metrics.too_large.clear()


@respx.mock
async def test_the_calendar_goes_through_the_guard_and_one_file_over_the_limit_leaves_the_other(env, clean_too_large):
    repo, client, sync = env
    client.reply_limit = lambda group: 200 if group == "discovery" else 10_000_000
    respx.get(TV_URL).respond(content=b'[' + b'{"a":"' + b"x" * 400 + b'"}]')
    respx.get(f"{SIMKL_DATA_URL}/calendar/anime.json").respond(json=[
        {"ids": {"simkl_id": 3}, "date": "2026-12-03T20:00:00+09:00", "episode": {"episode": 5}}])
    schedule = sync.schedules[0]
    entries = await schedule.upcoming()
    assert [(e.ids["simkl"], e.number) for e in entries] == [(3, 5)] and schedule.complete is False
    with pytest.raises(SimklReplyTooLarge):
        await client.get_calendar_file("tv", entries_of())


@respx.mock
async def test_the_schedule_reads_two_files_and_no_airing_or_account_calendar(env):
    repo, client, sync = env
    tv = respx.get(TV_URL).respond(json=FILE)
    anime = respx.get(f"{SIMKL_DATA_URL}/calendar/anime.json").respond(json=[])
    other = respx.route(host="api.simkl.com").respond(404)
    schedule = sync.schedules[0]
    assert len(await schedule.upcoming()) == 1 and schedule.complete and schedule.calendar_driven
    assert tv.call_count == 1 and anime.call_count == 1 and other.call_count == 0


# --- the upkeep outside the sync lock -----------------------------------------------------------------------------------

@pytest.fixture
async def local(tmp_path):
    repo = DatabaseRepository(str(tmp_path / "lock.db"))
    await repo.initialize([])
    engine = local_engine(repo)
    yield repo, engine
    await repo.close()


async def test_sync_returns_while_a_slow_upkeep_runs_and_two_upkeeps_never_overlap(local, no_spacing):
    repo, engine = local
    gate = asyncio.Event()
    entered = asyncio.Event()
    running, peak, rounds = [], [], []

    async def slow_enrich(show_ids=None, limit=None, pace=True):
        running.append(1)
        peak.append(len(running))
        rounds.append(list(show_ids or []))
        entered.set()
        await gate.wait()
        running.pop()
        return 0

    engine.enrich_titles = slow_enrich
    engine.refresh_episode_lists = lambda: asyncio.sleep(0, result=0)
    engine.sync_upcoming_schedule = lambda: asyncio.sleep(0, result=0)
    first = asyncio.create_task(engine.run_upkeep(touched=[1]))
    await asyncio.wait_for(entered.wait(), 2)
    # a person's Sync now: push and pull do not wait for the upkeep
    result = await asyncio.wait_for(engine.sync(upkeep="defer", trigger="manual"), 2)
    assert result["status"] == "success" and "enriched" not in result
    second = asyncio.create_task(engine.run_upkeep(touched=[2]))  # waits for the first
    await asyncio.sleep(0.05)
    third = await engine.run_upkeep(touched=[3])  # one is already waiting: it only adds its titles
    assert third == {"upkeep": "queued"}
    assert not second.done()
    gate.set()
    out = await asyncio.wait_for(asyncio.gather(first, second), 5)
    assert max(peak) == 1  # never two at once
    assert out[0]["sequel_checks"] == 0 and out[1]["enriched"] == 0
    assert rounds[0] == [1] or rounds[0] == []  # the first round took what was pending then
    assert sorted(x for r in rounds for x in r) == [1, 2, 3]  # and nothing was lost
    assert engine._pending_touched == set()


async def test_an_inline_sync_waits_for_its_upkeep_and_reports_its_counts(local, no_spacing):
    repo, engine = local
    engine.enrich_titles = lambda show_ids=None, limit=None, pace=True: asyncio.sleep(0, result=4)
    engine.refresh_episode_lists = lambda: asyncio.sleep(0, result=2)
    engine.sync_upcoming_schedule = lambda: asyncio.sleep(0, result=1)
    result = await engine.sync()
    assert (result["enriched"], result["episode_lists"], result["sequel_checks"], result["schedule"]) == (4, 2, 0, 1)


async def test_the_sync_lock_is_not_held_by_the_upkeep(local):
    repo, engine = local
    gate = asyncio.Event()

    async def slow(*a, **k):
        await gate.wait()
        return 0

    engine.enrich_titles = slow
    engine.refresh_episode_lists = lambda: asyncio.sleep(0, result=0)
    engine.sync_upcoming_schedule = lambda: asyncio.sleep(0, result=0)
    inline = asyncio.create_task(engine.sync())
    await asyncio.sleep(0.05)
    assert not engine._sync_lock.locked()  # the pull is done: the lock is free while the upkeep is slow
    assert engine._upkeep_lock.locked()
    gate.set()
    assert (await inline)["status"] == "success"


async def test_the_pull_failing_does_not_start_an_upkeep(local):
    repo, engine = local
    asked = []
    engine.run_upkeep = lambda *a, **k: asked.append(1) or asyncio.sleep(0, result={})

    async def failing(force_full):
        raise RuntimeError("boom")

    engine._pull = failing
    engine.library.remote = True  # a library with an account: it pulls
    engine.flush_outbox = lambda: asyncio.sleep(0, result=0)
    result = await engine.sync()
    assert result["status"] == "error" and asked == []


@pytest.fixture
async def container(tmp_path):
    config = AppConfig(drivers=DriversConfig(library="local", schedule=[], discovery=[]))
    config.database.db_path = str(tmp_path / "api.db")
    repo = DatabaseRepository(config.database.db_path, key_providers=("simkl",))
    await repo.initialize([])
    engine = local_engine(repo)
    c = AppContainer(config=config, repository=repo, drivers=local_drivers(engine), sync=engine,
                     optimizer=SubscriptionOptimizer(repository=repo, config=config.optimizer),
                     security=security_config, notifier=None)
    install(app, c)
    yield c
    await repo.close()
    if hasattr(app.state, "container"):
        del app.state.container


async def test_sync_now_answers_after_the_pull_while_the_upkeep_runs_in_the_background(container):
    c = container
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow_upkeep(touched=(), full=False):
        started.set()
        await gate.wait()
        return {}

    c.sync.run_upkeep = slow_upkeep
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await asyncio.wait_for(ac.post("/api/drivers/local/sync"), 5)
    assert resp.status_code == 200 and resp.json()["upkeep"] == "background" and resp.json()["status"] == "success"
    await asyncio.wait_for(started.wait(), 2)  # it was started, and is still going
    assert len(c.background) == 1
    gate.set()
    await asyncio.sleep(0.05)
    assert len(c.background) == 0
