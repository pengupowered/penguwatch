"""Reply-size limits through the sync: the library fetched a status at a time, a list that stays too large failing only
its media type (and removing nothing), the 24-hour memory and its two overrides, ratings, episode lists, the System
tab's list and the settings that set the limits."""

import json
from datetime import timedelta

import httpx
import pytest
import respx

from penguwatch import clock
from penguwatch.api.shows import list_episodes
from penguwatch.db.repository import DatabaseRepository
from penguwatch.drivers.guard import MB
from penguwatch.drivers.simkl.client import SIMKL_BASE_URL, SimklClient, SimklReplyTooLarge
from penguwatch.drivers.simkl.options import SimklOptions
from penguwatch.drivers.simkl.service import KEY_TOO_LARGE, SimklService
from penguwatch.models import ShowStatus
from penguwatch.observability import metrics
from tests.simkl_helpers import simkl_engine
from tests.test_two_way_sync import ACTIVITIES_1, EPISODES, MOVIE, SEVERANCE

ALL = f"{SIMKL_BASE_URL}/sync/all-items"
SETTING_HINT = "Raise 'Largest library list reply' in Settings → Advanced → SIMKL, then press Sync now."


def item(i: int, status: str, pad: int = 160) -> dict:
    return {"status": status, "user_rating": None, "watched_episodes_count": 0, "total_episodes_count": 3,
            "not_aired_episodes_count": 0, "last_watched_at": None,
            "show": {"title": f"Show {i:03d} " + "x" * pad, "year": 2020, "ids": {"simkl": 9000 + i}}, "seasons": []}


def size(payload) -> int:
    return len(json.dumps(payload).encode())


@pytest.fixture(autouse=True)
def fresh_metrics():
    metrics.too_large.clear()
    yield
    metrics.too_large.clear()


@pytest.fixture
async def env(make_sync_env):
    return await make_sync_env("limits.db", review_mode="off")


def mock_library(shows_by_status: dict, movies=None, activities=ACTIVITIES_1):
    """The account answers: the whole shows list, each status list, and the movies and anime lists."""
    respx.get(f"{SIMKL_BASE_URL}/sync/activities").respond(json=activities)
    everything = [i for items in shows_by_status.values() for i in items]
    routes = {"whole": respx.get(f"{ALL}/shows").respond(json={"shows": everything})}
    for status in ("watching", "plantowatch", "hold", "completed", "dropped"):
        routes[status] = respx.get(f"{ALL}/shows/{status}").respond(json={"shows": shows_by_status.get(status, [])})
    respx.get(f"{ALL}/anime").respond(json={})
    respx.get(f"{ALL}/movies").respond(json={"movies": [MOVIE] if movies is None else movies})
    return routes


async def titles(repo):
    return {t.ids["simkl"] for t in await repo.get_shows()}


# --- a library list over the limit: one status at a time ------------------------------------------------------------

@pytest.mark.asyncio
@respx.mock
async def test_a_library_list_over_the_limit_is_fetched_one_status_at_a_time_and_gives_the_whole_list(env):
    repo, client, sync = env
    lists = {"watching": [item(i, "watching") for i in range(4)], "completed": [item(i, "completed") for i in range(10, 13)]}
    routes = mock_library(lists)
    client.reply_limit = lambda group: 2048
    assert size({"shows": lists["watching"] + lists["completed"]}) > 2048 > max(size({"shows": v}) for v in lists.values())

    result = await sync.sync(deep=False)

    assert result["status"] == "success"
    assert routes["whole"].call_count == 1 and routes["watching"].call_count == 1 and routes["completed"].call_count == 1
    assert await titles(repo) == {9000 + i for i in (0, 1, 2, 3, 10, 11, 12)} | {2222}  # all shows, and the movie
    assert (await repo.get_show_by_external_id("simkl", 9010)).status == ShowStatus.COMPLETED
    assert await repo.get_state("driver.simkl.last_error") is None


@pytest.mark.asyncio
@respx.mock
async def test_the_whole_list_and_the_split_give_the_same_library(env, tmp_path):
    repo, client, sync = env
    lists = {"watching": [item(i, "watching") for i in range(4)], "completed": [item(i, "completed") for i in range(10, 13)]}
    mock_library(lists)
    client.reply_limit = lambda group: 2048
    await sync.sync(deep=False)
    split = {t.ids["simkl"]: t.status for t in await repo.get_shows()}

    other = DatabaseRepository(str(tmp_path / "whole.db"))
    await other.initialize([])
    client2 = SimklClient(client_id="cid", access_token="tok")
    sync2 = simkl_engine(client2, other)
    await other.set_state("sync_review_mode", "off")
    try:
        await sync2.sync(deep=False)  # the default limit: the whole list in one reply
        assert {t.ids["simkl"]: t.status for t in await other.get_shows()} == split
    finally:
        await client2.aclose()
        await other.close()


# --- one status still too large -------------------------------------------------------------------------------------

async def import_five(repo, sync):
    """Five shows in the library (two watching, three completed: not more, so a wrongly empty list WOULD remove them)."""
    lists = {"watching": [item(i, "watching") for i in range(2)], "completed": [item(i, "completed") for i in range(10, 13)]}
    routes = mock_library(lists)
    assert (await sync.sync(deep=False))["status"] == "success"
    assert len(await repo.get_shows()) == 6  # five shows and the movie
    return lists, routes


@pytest.mark.asyncio
@respx.mock
async def test_a_status_that_stays_too_large_fails_its_type_removes_nothing_and_the_others_still_sync(env):
    repo, client, sync = env
    lists, _ = await import_five(repo, sync)
    cursor_before = await repo.get_state("driver.simkl.cursor")
    shows_before = await titles(repo)

    # SIMKL now has one show fewer, and the movie rated 3; the completed list alone is over the limit
    lists["watching"] = lists["watching"][1:]
    routes = mock_library(lists, movies=[dict(MOVIE, user_rating=3)])
    client.reply_limit = lambda group: 1024
    assert size({"shows": lists["completed"]}) > 1024 > size({"shows": lists["watching"]})
    result = await sync.sync(force_full=True, deep=False)

    assert result["status"] == "error"
    error = result["error"]
    assert error == await repo.get_state("driver.simkl.last_error")
    assert "SIMKL's library list of shows, status completed is over the 1 KB limit" in error
    assert "so the shows library was not changed" in error
    assert error.endswith(SETTING_HINT)
    assert await titles(repo) == shows_before  # nothing removed, not even the show SIMKL no longer lists
    assert (await repo.get_show_by_external_id("simkl", 2222)).user_rating == 3  # the movies synced
    assert await repo.get_state("driver.simkl.cursor") == cursor_before  # the next pull reads the library again
    assert routes["completed"].call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_a_failed_type_does_not_stop_the_upkeep_after_the_pull(env):
    repo, client, sync = env
    lists, _ = await import_five(repo, sync)
    mock_library(lists)
    client.reply_limit = lambda group: 1024
    ran = []

    async def upkeep(*a, **k):
        ran.append("episodes")
        return 0
    sync.refresh_episode_lists = upkeep
    result = await sync.sync(force_full=True, deep=True)
    assert result["status"] == "error" and "was not changed" in result["error"] and ran == ["episodes"]


@pytest.mark.asyncio
@respx.mock
async def test_a_refused_list_is_not_asked_for_again_for_a_day_unless_the_limit_changed_or_sync_now(env, monkeypatch):
    repo, client, sync = env
    lists, _ = await import_five(repo, sync)
    routes = mock_library(lists)
    client.reply_limit = lambda group: 1024
    first = await sync.sync(force_full=True, deep=False)
    assert first["status"] == "error" and routes["completed"].call_count == 1

    whole_before = routes["whole"].call_count
    again = await sync.sync(force_full=True, deep=False)  # the timer: no new download
    assert routes["completed"].call_count == 1 and routes["whole"].call_count == whole_before
    assert again["error"] == first["error"]  # the same words, from the memory
    assert {r["what"] for r in metrics.too_large_list()} == {"library list of shows", "library list of shows, status completed"}

    await sync.sync(force_full=True, deep=False, trigger="manual")  # Sync now asks again
    assert routes["completed"].call_count == 2

    client.reply_limit = lambda group: 1100  # the limit changed (still too small): asks again
    await sync.sync(force_full=True, deep=False)
    assert routes["completed"].call_count == 3

    await sync.sync(force_full=True, deep=False)
    assert routes["completed"].call_count == 3  # remembered under the new limit

    real_now = clock.utc_now
    monkeypatch.setattr(clock, "utc_now", lambda: real_now() + timedelta(hours=25))
    await sync.sync(force_full=True, deep=False)  # a day later
    assert routes["completed"].call_count == 4

    client.reply_limit = lambda group: 10 * MB  # raised: the library syncs, and the memory is gone
    ok = await sync.sync(force_full=True, deep=False)
    assert ok["status"] == "success" and await repo.get_state("driver.simkl.last_error") is None
    assert await repo.get_state(KEY_TOO_LARGE) is None
    assert metrics.too_large_list() == []  # the whole list works again: nothing of it is over the limit any more


# --- ratings and removals -------------------------------------------------------------------------------------------

def moved(**tv):
    a = json.loads(json.dumps(ACTIVITIES_1))
    a["all"] = a["tv_shows"]["all"] = "2026-10-05T10:00:00Z"
    a["tv_shows"].update(tv)
    return a


@pytest.mark.asyncio
@respx.mock
async def test_ratings_over_the_limit_are_not_pulled_and_not_asked_again_for_a_day(env):
    repo, client, sync = env
    lists, _ = await import_five(repo, sync)
    mock_library(lists, activities=moved(rated_at="2026-10-05T10:00:00Z"))
    rated = respx.get(f"{SIMKL_BASE_URL}/sync/ratings/shows").respond(
        json={"shows": [dict(item(i, "completed"), user_rating=9) for i in range(10, 13)]})
    client.reply_limit = lambda group: 700
    result = await sync.sync(deep=False)
    assert result["status"] == "error"
    assert "SIMKL's ratings list of shows (changes only) is over the 700 bytes limit" in result["error"]
    assert "your shows ratings were not changed" in result["error"]
    assert "Raise 'Largest ratings list reply'" in result["error"]
    assert (await repo.get_show_by_external_id("simkl", 9010)).user_rating in (None, 0)
    await sync.sync(deep=False)
    assert rated.call_count == 1
    await sync.sync(deep=False, trigger="manual")
    assert rated.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_ids_over_the_limit_remove_nothing(env):
    """The list of ids that finds removed titles is too large: no title is removed (the pull has no listing)."""
    repo, client, sync = env
    lists, _ = await import_five(repo, sync)
    respx.clear()
    respx.get(f"{SIMKL_BASE_URL}/sync/activities").respond(json=moved(removed_from_list="2026-10-05T10:00:00Z"))
    ids = respx.get(f"{ALL}/shows", params={"extended": "simkl_ids_only"}).respond(
        json={"shows": [{"show": {"ids": {"simkl": 9000}}}]})  # SIMKL lists one show; four of ours are "missing"
    client.reply_limit = lambda group: 40 if group == "library" else 10 * MB
    before = await titles(repo)
    result = await sync.sync(deep=False)
    assert ids.call_count == 1
    assert result["status"] == "error" and "list of the shows ids is over the 40 bytes limit" in result["error"]
    assert "no shows titles were removed" in result["error"]
    assert await titles(repo) == before


# --- episode lists --------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
@respx.mock
async def test_an_episode_list_over_the_limit_keeps_the_stored_one_and_says_so(env):
    repo, client, sync = env
    respx.get(f"{SIMKL_BASE_URL}/sync/activities").respond(json=ACTIVITIES_1)
    respx.get(f"{ALL}/shows").respond(json={"shows": [SEVERANCE]})
    respx.get(f"{ALL}/anime").respond(json={})
    respx.get(f"{ALL}/movies").respond(json={"movies": []})
    route = respx.get(f"{SIMKL_BASE_URL}/tv/episodes/1400298").respond(json=EPISODES)
    await sync.sync(deep=False)
    show = await repo.get_show_by_external_id("simkl", 1400298)
    assert await sync.ensure_episode_list(show, max_age=timedelta(0), deadline=None)
    stored = [(e.season, e.number) for e in await repo.get_episodes(show.id)]
    assert (1, 3) in stored and route.call_count == 1
    old = (clock.utc_now() - timedelta(days=2)).isoformat()
    await repo.update_show_fields(show.id, {"episodes_synced_at": old, "status": "watching"})

    client.reply_limit = lambda group: 200  # smaller than the episode list
    shown = await list_episodes(show.id, refresh=False, repo=repo, sync=sync)  # a click on the title asks, and is refused
    assert shown["list_too_large"] is True and route.call_count == 2
    assert [(e.season, e.number) for e in await repo.get_episodes(show.id)] == stored  # the stored list stays
    (record,) = metrics.too_large_list()
    assert (record["title"], record["show_id"], record["limit_bytes"]) == ("Severance", show.id, 200)
    assert record["what"] == "episode list of tv title 1400298" and record["setting_label"] == "Largest episode list reply"

    await list_episodes(show.id, refresh=False, repo=repo, sync=sync)  # the next look does not download it again
    assert route.call_count == 2
    await sync.refresh_episode_lists()  # the background refresh asks once, fails and backs off for 24 hours
    assert route.call_count == 3
    await sync.refresh_episode_lists()
    assert route.call_count == 3
    shown = await list_episodes(show.id, refresh=True, repo=repo, sync=sync)  # the Refresh button always asks
    assert shown["list_too_large"] is True and route.call_count == 4

    client.reply_limit = lambda group: 10 * MB  # the limit was raised: the next refresh is at once, not in 24 hours
    await sync.refresh_episode_lists()
    assert route.call_count == 5 and metrics.too_large_list() == []
    shown = await list_episodes(show.id, refresh=False, repo=repo, sync=sync)
    assert shown["list_too_large"] is False


# --- the settings --------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
@respx.mock
async def test_the_settings_set_the_limits_of_the_running_client_live(tmp_path):
    repo = DatabaseRepository(str(tmp_path / "live.db"))
    await repo.initialize([])
    options = SimklOptions()
    service = await SimklService.create(repo, options, app_version="1")
    try:
        client = service.client
        assert [client.reply_limit(g) // MB for g in ("library", "ratings", "episodes", "discovery", "other")] == [
            128, 128, 64, 32, 16]
        respx.get(f"{SIMKL_BASE_URL}/sync/activities").respond(content=b'{"k":"' + b"x" * (MB + 10) + b'"}')
        options.max_other_reply_mb = 1  # what the settings manager does to the live options
        with pytest.raises(SimklReplyTooLarge):
            await client.get_activities()
        options.max_other_reply_mb = 2  # no restart in between
        assert await client.get_activities()
    finally:
        await service.aclose()
        await repo.close()


def test_the_simkl_options_and_settings_page_carry_the_six_limits():
    from penguwatch.settings import registry
    keys = {"simkl.max_library_reply_mb": 128, "simkl.max_ratings_reply_mb": 128, "simkl.max_episode_list_reply_mb": 64,
            "simkl.max_discovery_reply_mb": 32, "simkl.max_other_reply_mb": 16, "tvmaze.max_episode_list_reply_mb": 64}
    for key, default in keys.items():
        setting = registry.get(key)
        assert (setting.section, setting.live, setting.unit, setting.default()) == ("advanced", True, "MB", default)
        assert setting.constraints()["min"] == 1 and setting.constraints()["max"] == 1024
    assert registry.get("simkl.max_library_reply_mb").label == "Largest library list reply"
    assert "8 times its size in memory" in registry.get("simkl.max_library_reply_mb").effect  # (and the container note: see below)


# --- the System tab -------------------------------------------------------------------------------------------------

def test_the_list_is_newest_first_capped_at_twenty_and_clears_per_call():
    for n in range(25):
        metrics.record_too_large(f"SIMKL:call {n}", {"at": float(n), "what": f"call {n}"})
    listed = metrics.too_large_list()
    assert len(listed) == 20 and listed[0]["what"] == "call 24" and listed[-1]["what"] == "call 5"
    metrics.record_too_large("SIMKL:call 10", {"at": 99.0, "what": "call 10"})  # again: moves to the newest
    assert metrics.too_large_list()[0]["what"] == "call 10" and len(metrics.too_large_list()) == 20
    metrics.clear_too_large("SIMKL:call 10")
    assert all(r["what"] != "call 10" for r in metrics.too_large_list())


@pytest.mark.asyncio
async def test_the_system_api_lists_the_replies_over_the_limit(container):
    from httpx import ASGITransport, AsyncClient
    from penguwatch.main import app
    metrics.record_too_large("SIMKL:x", {"at": 1.0, "service": "SIMKL", "group": "library", "what": "library list of anime",
                                         "limit_bytes": 1024, "setting": "simkl.max_library_reply_mb",
                                         "setting_label": "Largest library list reply", "title": None, "show_id": None})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        data = (await ac.get("/api/system")).json()
    assert [r["what"] for r in data["too_large"]] == ["library list of anime"]
    assert data["too_large"][0]["setting_label"] == "Largest library list reply"


# --- review fixes -----------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
@respx.mock
async def test_in_review_mode_the_other_types_are_staged_and_nothing_is_staged_as_removed_for_the_refused_one(env):
    """I2: review mode is the default. A refused type must not take the other types' staged changes with it, and
    resolving them must not move the cursor past the refused type."""
    repo, client, sync = env
    lists, _ = await import_five(repo, sync)
    await repo.set_state("sync_review_mode", "on")
    cursor_before = await repo.get_state("driver.simkl.cursor")
    shows_before = await titles(repo)

    lists["watching"] = lists["watching"][1:]  # SIMKL no longer lists one show ...
    # ... and the movie is rated 3; SIMKL's activities moved, so the new cursor differs from the stored one
    mock_library(lists, movies=[dict(MOVIE, user_rating=3)], activities=moved(watching="2026-10-05T10:00:00Z"))
    client.reply_limit = lambda group: 1024  # the completed list is over it
    result = await sync.sync(force_full=True, deep=False)

    assert result["status"] == "error" and "was not changed" in result["error"]
    incoming = await sync.get_incoming()
    kinds = {(e["media"], e["kind"]) for e in incoming["entries"]}
    assert ("movie", "update") in kinds  # the movie's change is offered for review
    assert all(e["kind"] != "removed" for e in incoming["entries"])  # nothing of the refused type is "removed"
    assert json.loads(await repo.get_state("incoming_staged"))["cursor"] == json.loads(cursor_before)  # the OLD cursor

    await sync.resolve_incoming(None, True)
    assert (await repo.get_show_by_external_id("simkl", 2222)).user_rating == 3
    assert await repo.get_state("driver.simkl.cursor") == cursor_before  # resolving cannot move it past the refused type
    assert await titles(repo) == shows_before


@pytest.mark.asyncio
@respx.mock
async def test_discarding_an_outgoing_change_fetches_before_it_deletes(env):
    """N1: a refusal while restoring must leave the outbox rows and the title as they were."""
    repo, client, sync = env
    lists, _ = await import_five(repo, sync)
    await repo.set_state("sync_review_mode", "on")
    show = await repo.get_show_by_external_id("simkl", 9010)
    await sync.update_show_rating(show.id, 7)
    [row] = await repo.get_outbox()
    mock_library(lists)
    client.reply_limit = lambda group: 1024  # the account's completed list is over it
    with pytest.raises(SimklReplyTooLarge):
        await sync.discard_outgoing([row["id"]])
    assert [r["id"] for r in await repo.get_outbox()] == [row["id"]]  # not deleted
    assert (await repo.get_show_by_id(show.id)).user_rating == 7  # and not half restored
    client.reply_limit = lambda group: 10 * MB
    out = await sync.discard_outgoing([row["id"]])
    assert out["discarded"] == 1 and await repo.get_outbox() == []


@pytest.mark.asyncio
@respx.mock
async def test_disconnecting_forgets_refusals_and_a_login_sync_asks_again(env):
    """N2."""
    repo, client, sync = env
    lists, _ = await import_five(repo, sync)
    routes = mock_library(lists)
    client.reply_limit = lambda group: 1024
    await sync.sync(force_full=True, deep=False)
    assert routes["completed"].call_count == 1 and await repo.get_state(KEY_TOO_LARGE)
    await sync.sync(force_full=True, deep=False)
    assert routes["completed"].call_count == 1
    await sync.sync(force_full=True, deep=False, trigger="login")
    assert routes["completed"].call_count == 2
    await sync.library.disconnect()
    assert await repo.get_state(KEY_TOO_LARGE) is None


def test_a_stamp_in_the_future_does_not_keep_a_skip_alive():
    from penguwatch.drivers.simkl.service import _within
    now = clock.utc_now()
    assert _within((now - timedelta(hours=1)).isoformat(), timedelta(hours=24)) is True
    assert _within((now + timedelta(hours=1)).isoformat(), timedelta(hours=24)) is False
    assert _within((now - timedelta(hours=25)).isoformat(), timedelta(hours=24)) is False
    assert _within("garbage", timedelta(hours=24)) is False


@pytest.mark.asyncio
@respx.mock
async def test_a_refused_episode_list_is_remembered_across_a_restart(env):
    """N4: the skip and the checklist note come from the database, not from the in-memory System list."""
    repo, client, sync = env
    respx.get(f"{SIMKL_BASE_URL}/sync/activities").respond(json=ACTIVITIES_1)
    respx.get(f"{ALL}/shows").respond(json={"shows": [SEVERANCE]})
    respx.get(f"{ALL}/anime").respond(json={})
    respx.get(f"{ALL}/movies").respond(json={"movies": []})
    route = respx.get(f"{SIMKL_BASE_URL}/tv/episodes/1400298").respond(json=EPISODES)
    await sync.sync(deep=False)
    show = await repo.get_show_by_external_id("simkl", 1400298)
    await repo.update_show_fields(show.id, {"episodes_synced_at": (clock.utc_now() - timedelta(days=2)).isoformat()})
    client.reply_limit = lambda group: 200
    assert (await list_episodes(show.id, refresh=False, repo=repo, sync=sync))["list_too_large"] is True
    assert route.call_count == 1
    metrics.too_large.clear()  # a restart (or twenty other refusals) forgets the System tab's list ...
    shown = await list_episodes(show.id, refresh=False, repo=repo, sync=sync)
    assert shown["list_too_large"] is True and route.call_count == 1  # ... not the refusal: no new download, note stays
    client.reply_limit = lambda group: 10 * MB
    shown = await list_episodes(show.id, refresh=True, repo=repo, sync=sync)
    assert shown["list_too_large"] is False and await repo.get_state("episodes_too_large") is None


def test_the_help_text_says_what_a_limit_costs_in_memory():
    from penguwatch.settings import registry
    for key in ("simkl.max_library_reply_mb", "simkl.max_other_reply_mb", "tvmaze.max_episode_list_reply_mb"):
        effect = registry.get(key).effect
        assert "8 times its size in memory" in effect and "1.5 GB" in effect and "150 MB" in effect, key
