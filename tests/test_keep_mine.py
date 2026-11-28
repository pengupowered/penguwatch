"""'Keep mine' (decline an incoming change) queues the pushes that make the account match PenguWatch, field by field."""

import copy
import json

import httpx
import pytest
import respx

from penguwatch import clock
from penguwatch.drivers.base import Episode
from penguwatch.drivers.simkl.client import SIMKL_BASE_URL
from penguwatch.sync import ops as sync_ops
from tests.test_review_mode import changed_activities
from tests.test_two_way_sync import ACTIVITIES_1, MOVIE, SEVERANCE, mock_reads


@pytest.fixture
async def env(make_sync_env):
    return await make_sync_env("keep.db")


def remote_show(**changes):
    item = copy.deepcopy(SEVERANCE)
    item.update(changes)
    return item


async def first_import(repo, sync):
    mock_reads()
    await sync.sync(deep=False)
    return await repo.get_show_by_external_id("simkl", 1400298)


async def stage(sync, shows):
    respx.get(f"{SIMKL_BASE_URL}/sync/activities").respond(json=changed_activities())
    respx.get(f"{SIMKL_BASE_URL}/sync/all-items/shows").respond(json={"shows": shows})
    return await sync.sync(deep=False)


async def keep(sync):
    inc = await sync.get_incoming()
    assert len(inc["entries"]) == 1
    await sync.resolve_incoming([inc["entries"][0]["key"]], accept=False)


async def queued(repo, show_id=None):
    """(op, summary, episodes) of every queued row, oldest first; every row must be pre-approved."""
    out = []
    for o in await repo.get_outbox():
        assert o["approved"], o
        out.append((o["op"], o["summary"], [tuple(e) for e in o["payload"].get("episodes", [])]))
    return out


async def forget_episode_rows(repo, show):
    """Leaves the title with a watched count only (no per-episode rows, no stored list)."""
    async with repo.write() as db:
        await db.execute("DELETE FROM episodes WHERE show_id = ?", (show.id,))
    await repo.update_show_fields(show.id, {"episodes_synced_at": None})


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_remote_has_more_without_detail_unwatches_all_then_resends_local_episodes(env):
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await stage(sync, [remote_show(watched_episodes_count=4, seasons=None)])
    inc = await sync.get_incoming()
    assert [c["field"] for c in inc["entries"][0]["changes"]] == ["watched"]
    await keep(sync)
    rows = await queued(repo)
    assert [r[0] for r in rows] == ["unwatched", "watched", "status", "rate"]  # the imported title is rated: clearing drops it there
    assert rows[0][2] == [] and rows[1][2] == [(1, 1), (1, 2)] and rows[2][1].startswith("Set status")
    # the whole-title removal travels without an (empty) season list
    from penguwatch.drivers.simkl import payloads
    first = (await repo.get_outbox())[0]["operation"]
    assert "seasons" not in payloads.build(first)["shows"][0]
    assert (await repo.get_show_by_id(sev.id)).watched_episodes == 2


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_clearing_the_title_also_resends_its_rating(env):
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await repo.update_show_fields(sev.id, {"user_rating": 8})
    await stage(sync, [remote_show(watched_episodes_count=4, seasons=None, user_rating=8)])
    await keep(sync)
    rows = await queued(repo)
    assert [r[0] for r in rows] == ["unwatched", "watched", "status", "rate"]
    assert (await repo.get_outbox())[-1]["operation"].rating == 8


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_remote_zero_without_detail_sends_local_episodes_only(env):
    repo, client, sync = env
    await first_import(repo, sync)
    await stage(sync, [remote_show(watched_episodes_count=0, seasons=None)])
    await keep(sync)
    assert await queued(repo) == [("watched", "Mark S01E01 – S01E02 watched".replace(" – ", ", "), [(1, 1), (1, 2)])]


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_local_count_only_remote_has_fewer_sends_the_missing_first_episodes(env):
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await forget_episode_rows(repo, sev)  # local: 2 watched, no detail; the account lists only E01
    await stage(sync, [remote_show(watched_episodes_count=1,
                                   seasons=[{"number": 1, "episodes": [{"number": 1}]}])])
    await keep(sync)
    rows = await queued(repo)
    assert rows == [("watched", "Mark S01E02 watched", [(1, 2)])]


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_local_count_only_remote_has_more_unwatches_the_last_ones(env):
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await forget_episode_rows(repo, sev)
    await repo.update_show_fields(sev.id, {"watched_episodes": 1})
    await stage(sync, [remote_show(watched_episodes_count=3, seasons=[
        {"number": 1, "episodes": [{"number": 1}, {"number": 2}, {"number": 3}]}])])
    await keep(sync)
    assert await queued(repo) == [("unwatched", "Mark S01E02 – S01E03 unwatched".replace(" – ", ", "), [(1, 2), (1, 3)])]


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_local_zero_remote_has_some_unwatches_whole_title_and_restores_status(env):
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await forget_episode_rows(repo, sev)
    await repo.update_show_fields(sev.id, {"watched_episodes": 0})
    await stage(sync, [remote_show(watched_episodes_count=4, seasons=None)])
    await keep(sync)
    rows = await queued(repo)
    assert [r[0] for r in rows] == ["unwatched", "status", "rate"] and rows[0][2] == []


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_the_page_is_told_before_when_the_account_cannot_be_made_to_match(env):
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await forget_episode_rows(repo, sev)
    # a list was fetched (it knows no aired episode), and 5 are watched: it cannot name them
    await repo.update_show_fields(sev.id, {"watched_episodes": 5, "episodes_synced_at": "2026-11-27T10:00:00+00:00"})
    await stage(sync, [remote_show(watched_episodes_count=1, seasons=None)])
    ch = (await sync.get_incoming())["entries"][0]["changes"][0]
    assert ch["field"] == "watched" and "cannot" in ch["keep_note"] and "SIMKL" in ch["keep_note"]
    await keep(sync)  # nothing can be queued for it, and it must not fail
    assert await queued(repo) == []


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_a_matchable_entry_carries_no_note(env):
    repo, client, sync = env
    await first_import(repo, sync)
    await stage(sync, [remote_show(watched_episodes_count=4, seasons=None)])
    ch = (await sync.get_incoming())["entries"][0]["changes"][0]
    assert "keep_note" not in ch


@pytest.mark.asyncio
@respx.mock
async def test_rating_cleared_locally_sends_unrate(env):
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await repo.update_show_fields(sev.id, {"user_rating": None})
    await stage(sync, [remote_show()])
    await keep(sync)
    assert [r[:2] for r in await queued(repo)] == [("unrate", "Remove rating")]


@pytest.mark.asyncio
@respx.mock
async def test_removed_on_the_account_re_adds_status_rating_and_watched_episodes(env):
    repo, client, sync = env
    await first_import(repo, sync)
    acts = copy.deepcopy(ACTIVITIES_1)
    acts["all"] = acts["tv_shows"]["removed_from_list"] = "2026-10-06T10:00:00Z"
    respx.get(f"{SIMKL_BASE_URL}/sync/activities").respond(json=acts)
    respx.get(f"{SIMKL_BASE_URL}/sync/all-items/shows").respond(json={"shows": []})
    result = await env[2].sync(deep=False)
    assert result["staged"] == 1
    await keep(env[2])
    rows = await queued(repo)
    assert [r[0] for r in rows] == ["watched", "status", "rate"]  # status after the episodes, as after a clear
    assert rows[0][2] == [(1, 1), (1, 2)] and rows[1][1].startswith("Re-add to SIMKL")


@pytest.mark.asyncio
@respx.mock
async def test_removed_movie_on_the_account_is_re_added_with_its_rating(env):
    repo, client, sync = env
    await first_import(repo, sync)
    acts = copy.deepcopy(ACTIVITIES_1)
    acts["all"] = acts["movies"]["removed_from_list"] = "2026-10-06T10:00:00Z"
    respx.get(f"{SIMKL_BASE_URL}/sync/activities").respond(json=acts)
    respx.get(f"{SIMKL_BASE_URL}/sync/all-items/movies").respond(json={"movies": []})
    assert (await sync.sync(deep=False))["staged"] == 1
    await keep(sync)
    assert [r[0] for r in await queued(repo)] == ["status", "rate"]  # "completed" is a movie's watched state


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_only_fetches_the_episode_list_when_none_is_stored(env):
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await forget_episode_rows(repo, sev)  # a count of 2, no list yet: the catalogue has one
    await stage(sync, [remote_show(watched_episodes_count=4, seasons=None)])
    assert "keep_note" not in (await sync.get_incoming())["entries"][0]["changes"][0]
    await keep(sync)
    rows = await queued(repo)
    assert [r[0] for r in rows] == ["unwatched", "watched", "status", "rate"] and rows[1][2] == [(1, 1), (1, 2)]


# --- Keep mine takes episodes off the account only when PenguWatch names every one it counts (merge review F1, F2) ---

def whole_title_cleared(rows):
    return any(op == "unwatched" and eps == [] for op, _, eps in rows)


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_more_than_the_marked_episodes_and_the_list_cannot_name_them_takes_nothing_away(env):
    """PenguWatch counts 5 but has only S01E01-02 marked (count-only progress beyond its rows) and the title's list has
    3 aired episodes: it cannot say which 5. The account (7, no detail) must not be cleared down to 2."""
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await repo.update_show_fields(sev.id, {"watched_episodes": 5})
    await stage(sync, [remote_show(watched_episodes_count=7, seasons=None)])
    await keep(sync)
    assert await queued(repo) == []


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_more_than_the_marked_episodes_named_by_the_list_clears_and_sends_every_one(env):
    """Count 3, S01E01-02 marked: the title's list (SIMKL's own numbering) has 3 aired episodes, which name all 3."""
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await repo.update_show_fields(sev.id, {"watched_episodes": 3})
    await stage(sync, [remote_show(watched_episodes_count=7, seasons=None)])
    await keep(sync)
    rows = await queued(repo)
    assert [r[0] for r in rows] == ["unwatched", "watched", "status", "rate"]
    assert rows[0][2] == [] and rows[1][2] == [(1, 1), (1, 2), (1, 3)]


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_account_has_fewer_and_penguwatch_cannot_name_all_only_adds_the_named_ones(env):
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await repo.update_show_fields(sev.id, {"watched_episodes": 5})
    await stage(sync, [remote_show(watched_episodes_count=1, seasons=None)])
    await keep(sync)
    rows = await queued(repo)
    assert [(op, eps) for op, _, eps in rows] == [("watched", [(1, 1), (1, 2)])]  # no clear, no status or rating


class OtherNumbering:
    """A catalogue that is not the library driver's (as TVmaze is for an anime): its numbers may not be the account's."""

    key_provider = "tmdb"  # Severance has a tmdb id, so catalog_for picks this one when SIMKL's is not in the chain

    async def episodes(self, media_type, ids):
        return [Episode(season=1, number=n, air_date="2020-01-01") for n in (1, 2, 3)]


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_episodes_numbered_by_another_catalogue_never_clear_the_account(env):
    repo, client, sync = env
    sev = await first_import(repo, sync)
    sync.catalogs = [OtherNumbering()]
    assert sync.catalog_for(sev).key_provider == "tmdb"
    await stage(sync, [remote_show(watched_episodes_count=4, seasons=None)])
    ch = (await sync.get_incoming())["entries"][0]["changes"][0]
    assert "cannot" in ch["keep_note"] and "keeps its count" in ch["keep_note"]  # said before the person chooses
    await keep(sync)
    assert await queued(repo) == []


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_another_catalogues_numbers_with_fewer_on_the_account_only_adds(env):
    repo, client, sync = env
    await first_import(repo, sync)
    sync.catalogs = [OtherNumbering()]
    await stage(sync, [remote_show(watched_episodes_count=1, seasons=None)])
    ch = (await sync.get_incoming())["entries"][0]["changes"][0]
    assert "only marks the 2" in ch["keep_note"]
    await keep(sync)
    rows = await queued(repo)
    assert [(op, eps) for op, _, eps in rows] == [("watched", [(1, 1), (1, 2)])] and not whole_title_cleared(rows)


@pytest.mark.asyncio
@respx.mock
async def test_watched_count_whole_title_clear_sends_watched_specials_again(env):
    """Specials (season 0) are not in the count, but a whole-title clear removes them too: they go again."""
    repo, client, sync = env
    sev = await first_import(repo, sync)
    await repo.set_episodes_watched(sev.id, [(0, 1)], True)
    await stage(sync, [remote_show(watched_episodes_count=4, seasons=None)])
    await keep(sync)
    rows = await queued(repo)
    assert [r[0] for r in rows] == ["unwatched", "watched", "status", "rate"]
    assert rows[0][2] == [] and rows[1][2] == [(0, 1), (1, 1), (1, 2)]


@pytest.mark.asyncio
@respx.mock
async def test_rows_that_restore_a_cleared_history_are_never_given_up_on(env):
    """The account's history is cleared first; if SIMKL then refuses the episodes that put it back (a 400, three
    times), that row is not dropped like any other refused row: it stays (retrying), its title's status and rating
    wait behind it, and it goes out once SIMKL takes it. An ordinary refused row is still dropped after three tries."""
    repo, client, sync = env
    await first_import(repo, sync)
    await stage(sync, [remote_show(watched_episodes_count=4, seasons=None)])
    await keep(sync)
    assert [r[0] for r in await queued(repo)] == ["unwatched", "watched", "status", "rate"]
    movie = await repo.get_show_by_external_id("simkl", 2222)
    await sync._queue(sync_ops.movie_op(movie, True, clock.iso(clock.utc_now())), movie, force_approved=True)

    history = respx.post(f"{SIMKL_BASE_URL}/sync/history").respond(400, json={"error": "bad request"})
    respx.post(url__startswith=SIMKL_BASE_URL).respond(201, json={})
    for _ in range(4):
        await sync.flush_outbox()
        await repo.release_outbox_backoff()
    left = await repo.get_outbox()
    assert [(r["remote_id"], r["op"]) for r in left] == [(1400298, "watched"), (1400298, "status"), (1400298, "rate")]
    assert left[0]["attempts"] == 4 and left[0]["last_error"] and left[0]["payload"]["restores"]
    assert all(r["attempts"] == 0 for r in left[1:])  # held behind it, never sent
    history.respond(201, json={})
    await sync.flush_outbox()
    assert await repo.get_outbox() == []
