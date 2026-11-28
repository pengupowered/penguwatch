"""Background upkeep without parsing the library, one write per enriched title (P3), and clicks that do not wait for
the catalogue when an episode list is stored (P6)."""

import asyncio
import time
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest

from penguwatch import clock
from penguwatch.drivers.base import BuiltinRatingSource
from penguwatch.models import MediaType, Priority, ServiceConfig, Show, ShowStatus
from penguwatch.ratings import RatingValue
from penguwatch.sync import enrich, episode_lists


@pytest.fixture
async def env(make_sync_env, monkeypatch):
    monkeypatch.setattr(enrich, "CALL_SPACING_S", 0)
    return await make_sync_env("upkeep.db", [ServiceConfig(id="apple_tv", name="Apple TV+", monthly_cost=9.99)],
                               retry0=False)


def count_writes(repo):
    """Wraps repo.write; returns the list that gets one entry per write transaction."""
    writes = []
    original = repo.write

    @asynccontextmanager
    async def counted():
        writes.append(1)
        async with original() as db:
            yield db

    repo.write = counted
    return writes


# --- P3: one write transaction per enriched title ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_store_details_writes_fields_ratings_and_names_in_one_transaction(env):
    repo, client, sync = env
    await repo.seed_builtin_rating_sources([BuiltinRatingSource(id="tvmaze", name="TVmaze", label="TVM")])
    sid = await repo.upsert_show(Show(ids={"simkl": 5}, title="Kyojin"))
    writes = count_writes(repo)
    await repo.store_details(sid, {"network": "NHK", "enriched_at": "2026-11-27T00:00:00+00:00"},
                             {"tvmaze": RatingValue(value=7.5, votes=12)}, ("Attack on Titan", ["AoT"]))
    assert len(writes) == 1
    show = await repo.get_show_by_id(sid)
    assert (show.network, show.en_title, show.alt_titles) == ("NHK", "Attack on Titan", ["AoT"])
    assert show.ratings["tvmaze"].value == 7.5 and show.ratings["tvmaze"].votes == 12
    assert [s.title for s in await repo.get_shows(search_query="aot")] == ["Kyojin"]  # search text refreshed


@pytest.mark.asyncio
async def test_a_refused_rating_skips_only_the_rating(env):
    repo, client, sync = env
    await repo.seed_builtin_rating_sources([BuiltinRatingSource(id="tvmaze", name="TVmaze", label="TVM")])
    sid = await repo.upsert_show(Show(ids={"simkl": 5}, title="Kyojin"))
    await repo.store_details(sid, {"network": "NHK"}, {"tvmaze": RatingValue(value=99), "gone": RatingValue(value=1)},
                             None)
    show = await repo.get_show_by_id(sid)
    assert show.network == "NHK" and show.ratings == {}
    assert show.alt_titles == [] and (await repo.get_unchecked_title_ids(["simkl"])) == {sid}  # names: not checked


@pytest.mark.asyncio
async def test_enriching_a_title_is_one_write(env):
    repo, client, sync = env
    sid = await repo.upsert_show(Show(ids={"simkl": 4242}, title="T"))

    async def get_details(media, simkl_id):
        return {"network": "Apple TV+", "overview": "Plot", "en_title": "The T", "alt_titles": [{"title": "Tee"}]}

    client.get_details = get_details
    writes = count_writes(repo)
    assert await sync.enrich_titles([sid]) == 1
    assert len(writes) == 1
    show = await repo.get_show_by_id(sid)
    assert show.network == "Apple TV+" and show.service_id == "apple_tv" and show.enriched_at


# --- P3: the upkeep decides on light rows ------------------------------------------------------------------------

async def _varied(repo):
    today = clock.today()
    specs = [
        dict(title="Out by date", released_on="2020-01-01", status=ShowStatus.WATCHING, priority=Priority.HIGH,
             imdb_rating=8.0),
        dict(title="Not out", released_on=(today + timedelta(days=30)).isoformat(), status=ShowStatus.PLANTOWATCH),
        dict(title="Undated, watched", watched_episodes=2, status=ShowStatus.WATCHING),
        dict(title="Undated, year only", year=2019, aired_episodes=3, status=ShowStatus.HOLD, priority=Priority.LOW),
        dict(title="Undated anime", media_type=MediaType.ANIME, status=ShowStatus.COMPLETED, is_ended=True),
        dict(title="Movie", media_type=MediaType.MOVIE, status=ShowStatus.PLANTOWATCH, imdb_rating=6.0),
        dict(title="Same", imdb_rating=7.0), dict(title="Same", imdb_rating=7.0),
    ]
    ids = []
    for i, spec in enumerate(specs):
        ids.append(await repo.upsert_show(Show(ids={"simkl": 100 + i, "imdb": f"tt{i}"}, **spec)))
    await repo.upsert_episode_list(ids[2], [{"season": 1, "number": 1, "air_date": "2021-01-01"}])
    await repo.upsert_episode_list(ids[6], [{"season": 1, "number": 1, "air_date": "2099-01-01",
                                             "air_at": "2099-01-01T20:00:00Z"}])
    await repo.update_show_fields(ids[0], {"enriched_at": "2026-01-01T00:00:00+00:00",
                                           "episodes_synced_at": "2026-01-02T00:00:00+00:00",
                                           "next_episode_air_date": "2099-02-01", "next_episode_air_at": "2099-02-01T01:00:00Z"})
    local = await repo.upsert_show(Show(ids={"local": "x1"}, title="Hand-made"))  # no catalogue id
    return ids + [local]


@pytest.mark.asyncio
async def test_upkeep_rows_say_what_the_parsed_titles_say(env):
    repo, client, sync = env
    await _varied(repo)
    providers = sync._catalog_providers()
    rows = await repo.upkeep_titles(providers)
    shows = await repo.get_shows()
    assert [r.id for r in rows] == [s.id for s in shows]  # the library's default order
    for r, s in zip(rows, shows):
        assert (r.title, r.media_type, r.status, r.is_ended, r.is_released, r.released_on, r.enriched_at,
                r.episodes_synced_at, r.next_episode_air_at, r.next_episode_air_date) == \
            (s.title, s.media_type, s.status, s.is_ended, s.is_released, s.released_on, s.enriched_at,
             s.episodes_synced_at, s.next_episode_air_at, s.next_episode_air_date)
        assert r.ids == {p: v for p, v in s.ids.items() if p in providers}
        assert bool(sync.catalog_for(r)) == bool(sync.catalog_for(s))


@pytest.mark.asyncio
async def test_the_upkeep_never_parses_the_library(env, monkeypatch):
    repo, client, sync = env
    ids = await _varied(repo)

    async def no(*a, **k):
        raise AssertionError("the upkeep parsed the whole library")

    monkeypatch.setattr(repo, "get_shows", no)
    monkeypatch.setattr(repo, "_parse_all_shows", no)
    fetched = []

    async def get_details(media, simkl_id):
        fetched.append(simkl_id)
        return {"network": "HBO"}

    client.get_details = get_details
    assert await sync.enrich_titles() > 0 and fetched
    listed = []

    async def refresh(show):
        assert isinstance(show, Show)  # the fetch gets the whole title
        listed.append(show.id)
        return True

    sync._refresh_show_episodes = refresh
    assert await sync.refresh_episode_lists() == len(listed) > 0
    assert ids[-1] not in listed  # no catalogue knows it


# --- P6: a click with a stored list does not wait for the catalogue ----------------------------------------------

async def slow_catalogue(client, gate, calls):
    async def get_episodes(media, simkl_id):
        calls.append(simkl_id)
        await gate.wait()
        return [{"type": "episode", "season": 1, "episode": n, "title": f"New {n}", "date": "2026-01-0%dT00:00:00Z" % n}
                for n in (1, 2, 3, 4)]
    client.get_episodes = get_episodes


async def _show_with_old_list(repo):
    sid = await repo.upsert_show(Show(ids={"simkl": 77}, title="Slow", status=ShowStatus.WATCHING, aired_episodes=3,
                                      total_episodes=3))
    await repo.upsert_episode_list(sid, [{"season": 1, "number": n, "title": f"Old {n}", "air_date": "2025-01-0%d" % n}
                                         for n in (1, 2, 3)])
    await repo.update_show_fields(sid, {"episodes_synced_at": "2020-01-01T00:00:00+00:00"})  # older than 12 h
    await repo.recompute_progress_from_episodes(sid)
    return sid


@pytest.mark.asyncio
async def test_a_click_with_an_old_list_answers_at_once_and_refreshes_it_behind(env):
    repo, client, sync = env
    sid = await _show_with_old_list(repo)
    gate, calls = asyncio.Event(), []
    await slow_catalogue(client, gate, calls)
    t0 = time.perf_counter()
    show = await sync.set_season_watched(sid, 1, True)
    again = await sync.mark_next_episode(sid)  # a second click while the fetch runs: no second fetch
    assert time.perf_counter() - t0 < 1.0  # the deadline (3 s) is not waited for
    assert show.watched_episodes == 3 and again is not None
    assert calls == [77]
    gate.set()  # the catalogue answers: the list is replaced behind the click
    for _ in range(100):
        await asyncio.sleep(0.02)
        if not episode_lists._BACKGROUND_LISTS:
            break
    assert not episode_lists._BACKGROUND_LISTS and not episode_lists._LATE_REFRESHES
    assert len(await repo.get_episodes(sid)) == 4
    assert (await repo.get_show_by_id(sid)).episodes_synced_at > "2020-01-01T00:00:00+00:00"


@pytest.mark.asyncio
async def test_a_click_without_a_list_still_waits_for_it(env, monkeypatch):
    repo, client, sync = env
    monkeypatch.setattr(episode_lists, "REQUEST_DEADLINE_S", 0.3)
    sid = await repo.upsert_show(Show(ids={"simkl": 78}, title="Never listed", status=ShowStatus.WATCHING,
                                      aired_episodes=3))
    gate, calls = asyncio.Event(), []
    await slow_catalogue(client, gate, calls)
    t0 = time.perf_counter()
    await sync.set_season_watched(sid, 1, True)
    assert time.perf_counter() - t0 >= 0.3 and calls == [78]  # it waited (up to the deadline) for the list
    gate.set()
    await asyncio.sleep(0.2)
