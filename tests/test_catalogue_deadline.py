"""A request waits only a few seconds for a slow catalogue; it answers from what is stored and the fetch finishes later."""

import asyncio
import time

import pytest
from httpx import ASGITransport, AsyncClient

from penguwatch.api.deps import install
from penguwatch.models import MediaType, ServiceConfig, Show, ShowStatus
from penguwatch.main import app
from penguwatch.sync import episode_lists


@pytest.fixture
async def env(make_sync_env):
    return await make_sync_env("deadline.db", [ServiceConfig(id="apple_tv", name="Apple TV+", monthly_cost=9.99)],
                               retry0=False)


async def slow_catalogue(client, gate, calls):
    async def get_episodes(media, simkl_id):
        calls.append(simkl_id)
        await gate.wait()  # a catalogue that does not answer until the test lets it
        return [{"type": "episode", "season": 1, "episode": n, "title": f"E{n}", "date": "2026-01-0%dT00:00:00Z" % n}
                for n in (1, 2, 3)]
    client.get_episodes = get_episodes


async def new_show(repo, **fields):
    sid = await repo.upsert_show(Show(ids={"simkl": 77}, title="Slow", media_type=MediaType.SHOW, status=ShowStatus.WATCHING,
                                      watched_episodes=1, aired_episodes=3, total_episodes=3))
    if fields:
        await repo.update_show_fields(sid, fields)
    return sid


@pytest.mark.asyncio
async def test_a_slow_catalogue_does_not_hold_up_a_request(env):
    repo, client, sync = env
    gate, calls = asyncio.Event(), []
    await slow_catalogue(client, gate, calls)
    show = await repo.get_show_by_id(await new_show(repo))
    t0 = time.perf_counter()
    assert await sync.ensure_episode_list(show, deadline=0.1) is False  # nothing stored yet
    assert time.perf_counter() - t0 < 1.0 and calls == [77]
    assert (await repo.get_show_by_id(show.id)).episodes_synced_at is None
    gate.set()  # the catalogue answers late: the fetch that was left running stores the list
    for _ in range(100):
        await asyncio.sleep(0.02)
        if (await repo.get_show_by_id(show.id)).episodes_synced_at:
            break
    assert (await repo.get_show_by_id(show.id)).episodes_synced_at
    assert len(await repo.get_episodes(show.id)) == 3
    assert not episode_lists._LATE_REFRESHES


@pytest.mark.asyncio
async def test_a_slow_refresh_of_a_stored_list_answers_with_the_stored_one(env):
    repo, client, sync = env
    sid = await new_show(repo)
    await repo.upsert_episode_list(sid, [{"season": 1, "number": 1, "title": "Old", "air_date": "2025-01-01"}])
    await repo.update_show_fields(sid, {"episodes_synced_at": "2020-01-01T00:00:00+00:00"})  # stale: due a refresh
    gate, calls = asyncio.Event(), []
    await slow_catalogue(client, gate, calls)
    show = await repo.get_show_by_id(sid)
    assert await sync.ensure_episode_list(show, deadline=0.05) is True  # a stored list exists
    gate.set()
    await asyncio.sleep(0.2)


@pytest.mark.asyncio
async def test_the_episodes_endpoint_answers_from_the_stored_list_within_the_deadline(env, monkeypatch):
    repo, client, sync = env
    monkeypatch.setattr(episode_lists, "REQUEST_DEADLINE_S", 0.1)
    sid = await new_show(repo)
    await repo.upsert_episode_list(sid, [{"season": 1, "number": 1, "title": "Stored", "air_date": "2025-01-01"}])
    gate, calls = asyncio.Event(), []
    await slow_catalogue(client, gate, calls)
    from penguwatch.api.shows import list_episodes
    t0 = time.perf_counter()
    body = await list_episodes(sid, refresh=False, repo=repo, sync=sync)
    assert time.perf_counter() - t0 < 2.0 and calls == [77]
    assert [e["title"] for e in body["seasons"][0]["episodes"]] == ["Stored"]
    assert body["complete_list"] is False
    gate.set()
    await asyncio.sleep(0.3)
    body = await list_episodes(sid, refresh=False, repo=repo, sync=sync)
    assert body["complete_list"] is True and len(body["seasons"][0]["episodes"]) == 3  # the next look has the full list


# --- a list fetched in the background seeds watched flags only for a title that had no list (merge review F3) ---

def watched_of(eps):
    return {(e.season, e.number) for e in eps if e.is_watched}


async def finish_background(gate):
    gate.set()
    await asyncio.gather(*list(episode_lists._LATE_REFRESHES), return_exceptions=True)


@pytest.mark.asyncio
async def test_unwatching_on_a_stale_list_is_not_undone_by_the_background_fetch(env):
    """The stored list is older than 12 h, so a click uses it at once and fetches it again in the background with the
    title as it was before the click (1 watched). Unwatching everything leaves no watched episode: the fetch must not
    seed the old count back (Keep mine would then push it)."""
    repo, client, sync = env
    sid = await new_show(repo)
    await repo.upsert_episode_list(sid, [{"season": 1, "number": n, "title": f"E{n}", "air_date": f"2026-01-0{n}"}
                                         for n in (1, 2, 3)])
    await repo.set_episodes_watched(sid, [(1, 1)], True)
    await repo.update_show_fields(sid, {"episodes_synced_at": "2020-01-01T00:00:00+00:00"})
    assert (await repo.recompute_progress_from_episodes(sid)).watched_episodes == 1
    gate, calls = asyncio.Event(), []
    await slow_catalogue(client, gate, calls)
    await sync.set_watched_count(sid, 0)
    assert calls == [77] and watched_of(await repo.get_episodes(sid)) == set()  # fetching in the background
    await finish_background(gate)
    show = await repo.get_show_by_id(sid)
    assert (watched_of(await repo.get_episodes(sid)), show.watched_episodes) == (set(), 0)
    assert show.episodes_synced_at > "2020-01-01"  # the list itself was stored


@pytest.mark.asyncio
async def test_the_first_list_of_a_count_only_title_still_seeds_its_watched_flags(env):
    repo, client, sync = env
    sid = await new_show(repo)  # 1 watched, no list
    gate, calls = asyncio.Event(), []
    await slow_catalogue(client, gate, calls)
    gate.set()
    assert await sync.ensure_episode_list(await repo.get_show_by_id(sid), deadline=None)
    assert watched_of(await repo.get_episodes(sid)) == {(1, 1)}
    assert (await repo.get_show_by_id(sid)).watched_episodes == 1


@pytest.mark.asyncio
async def test_a_first_list_seeds_the_count_the_title_has_when_it_lands(env):
    """The count changed while the catalogue was slow (+1 on a title without a list): the list seeds that count, not
    the one the title had when the fetch began."""
    repo, client, sync = env
    sid = await new_show(repo)  # 1 watched, no list
    gate, calls = asyncio.Event(), []
    await slow_catalogue(client, gate, calls)
    assert await sync.ensure_episode_list(await repo.get_show_by_id(sid), deadline=0.05) is False
    await repo.update_show_progress(sid, 2)
    await finish_background(gate)
    assert watched_of(await repo.get_episodes(sid)) == {(1, 1), (1, 2)}
    assert (await repo.get_show_by_id(sid)).watched_episodes == 2


@pytest.mark.asyncio
async def test_a_count_from_a_count_only_pull_is_seeded_by_the_next_list_refresh(env):
    """A title that has a list but no watched episode gets a count from the library (e.g. marked completed in bulk,
    no seasons in the entry): the next list refresh seeds that count instead of recounting it to 0."""
    repo, client, sync = env
    sid = await new_show(repo)
    await repo.upsert_episode_list(sid, [{"season": 1, "number": n, "title": f"E{n}", "air_date": f"2026-01-0{n}"}
                                         for n in (1, 2, 3)])
    await repo.update_show_fields(sid, {"episodes_synced_at": "2020-01-01T00:00:00+00:00", "watched_episodes": 2})
    gate, calls = asyncio.Event(), []
    gate.set()
    await slow_catalogue(client, gate, calls)
    assert await sync.ensure_episode_list(await repo.get_show_by_id(sid), deadline=5) is True
    assert calls == [77]
    assert watched_of(await repo.get_episodes(sid)) == {(1, 1), (1, 2)}
    assert (await repo.get_show_by_id(sid)).watched_episodes == 2
