"""Air dates are days where the household is, not where the broadcaster is.

SIMKL dates an anime episode at midnight Tokyo time ("2026-11-26T00:00:00+09:00"): that is 10:00 on 25 Nov in New
York. Cutting the string to its first ten characters dated every anime episode a day late, so a new episode stayed
"not aired" for a day after SIMKL showed it (owner, 2026-11-25: Tensei Shitara Ken Deshita II episode 9).
"""

from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pytest

from penguwatch import clock
from penguwatch.drivers.simkl import mapper as simkl_mapper
from penguwatch.drivers.tvmaze import mapper as tvmaze_mapper
from penguwatch.models import MediaType, Show, ShowStatus
from penguwatch.release import local_day
from penguwatch.sync import enrich

NEW_YORK = ZoneInfo("America/New_York")
TOKYO = ZoneInfo("Asia/Tokyo")


@pytest.fixture
def in_new_york():
    clock.configure("America/New_York")
    yield
    clock.configure(None)


@pytest.mark.parametrize("value, zone, expected", [
    ("2026-11-26T00:00:00+09:00", NEW_YORK, "2026-11-25"),  # midnight in Tokyo is the morning before in New York
    ("2026-11-26T00:00:00+09:00", TOKYO, "2026-11-26"),
    ("2026-11-25T22:00:00-05:00", NEW_YORK, "2026-11-25"),  # a US evening show stays on its day
    ("2026-11-25T22:00:00-05:00", TOKYO, "2026-11-26"),
    ("2026-10-09T02:00:00Z", NEW_YORK, "2026-10-08"),       # SIMKL's first_aired in UTC
    ("2026-10-09T02:00:00z", NEW_YORK, "2026-10-08"),
    ("2026-07-15", NEW_YORK, "2026-07-15"),                 # a plain date is a day already
    ("2026-07-15T23:30:00", TOKYO, "2026-07-15"),           # no offset: nothing to convert from
    ("2026-02-30T00:00:00Z", NEW_YORK, None),
    ("soon", NEW_YORK, None),
    ("", NEW_YORK, None),
    (None, NEW_YORK, None),
])
def test_local_day(value, zone, expected):
    assert local_day(value, zone) == expected


def test_simkl_anime_episode_is_dated_on_the_household_day(in_new_york):
    raw = [{"type": "episode", "episode": 8, "date": "2026-11-19T00:00:00+09:00"},
           {"type": "episode", "episode": 9, "date": "2026-11-26T00:00:00+09:00"},
           {"type": "episode", "episode": 10, "date": None}]
    eps = simkl_mapper.parse_episodes(raw, "anime")
    assert [(e.number, e.air_date) for e in eps] == [(8, "2026-11-18"), (9, "2026-11-25"), (10, None)]


def test_simkl_us_episode_keeps_its_day(in_new_york):
    eps = simkl_mapper.parse_episodes([{"type": "episode", "season": 29, "episode": 6,
                                        "date": "2026-11-25T22:00:00-05:00"}], "tv")
    assert eps[0].air_date == "2026-11-25"


def test_simkl_calendar_schedule_and_first_aired_use_the_household_day(in_new_york):
    items = [{"ids": {"simkl_id": 2086926}, "date": "2026-11-26T01:00:00+09:00", "episode": {"season": 1, "episode": 9}},
             {"ids": {"simkl_id": 1}, "date": None, "episode": {"episode": 1}}]
    entries = simkl_mapper.calendar_file_entries(items, "anime")
    assert [(e.ids, e.number, e.air_date) for e in entries] == [({"simkl": 2086926}, 9, "2026-11-25")]
    assert simkl_mapper.released_on({"first_aired": "2026-09-30T15:00:00Z"}) == "2026-09-30"
    assert simkl_mapper.released_on({"first_aired": "2026-10-09T02:00:00Z"}) == "2026-10-08"
    assert simkl_mapper.released_on({"released": "2026-07-15"}) == "2026-07-15"


def test_tvmaze_uses_the_moment_it_airs_when_it_has_one(in_new_york):
    raw = [{"id": 1, "season": 1, "number": 9, "airdate": "2026-11-26", "airstamp": "2026-11-25T15:00:00+00:00"},
           {"id": 2, "season": 1, "number": 10, "airdate": "2026-12-03", "airstamp": None},
           {"id": 3, "season": 1, "number": 11, "airdate": "2026-12-10"}]
    eps = tvmaze_mapper.parse_episodes(raw)
    assert [e.air_date for e in eps] == ["2026-11-25", "2026-12-03", "2026-12-10"]
    show = {"id": 7, "name": "X", "type": "Animation",
            "_embedded": {"nextepisode": {"season": 1, "number": 9, "airdate": "2026-11-26",
                                          "airstamp": "2026-11-25T15:00:00+00:00"}}}
    assert tvmaze_mapper.next_episode(show).air_date == "2026-11-25"


# --- the count moves on the day, without waiting for the next fetch of the list -----------------------------------

@pytest.fixture
async def env(make_sync_env, monkeypatch):
    monkeypatch.setattr(enrich, "CALL_SPACING_S", 0)
    repo, _client, sync = await make_sync_env("airdates.db", [], retry0=False)
    return repo, sync


async def watching_show_with_episode_9_due(repo, synced_at):
    show_id = await repo.upsert_show(Show(title="Tensei Shitara Ken Deshita II", ids={"simkl": 2086926},
                                          media_type=MediaType.ANIME, status=ShowStatus.WATCHING, year=2026))
    days = {7: "2026-11-11", 8: "2026-11-18", 9: "2026-11-25", 10: "2026-12-02"}
    await repo.upsert_episode_list(show_id, [{"show_id": show_id, "ids": {}, "season": 1, "number": n,
                                              "title": f"Episode {n}", "air_date": day} for n, day in days.items()])
    await repo.set_episodes_watched(show_id, [(1, 7), (1, 8)], True)
    await repo.update_show_fields(show_id, {"episodes_synced_at": synced_at})
    await repo.recompute_progress_from_episodes(show_id)  # as of the day before episode 9
    return show_id


async def test_the_count_moves_on_the_day_the_next_episode_airs(env, monkeypatch):
    repo, sync = env
    fetched = []

    async def no_fetch(show):  # the list was fetched minutes ago: no request, the stored list is enough
        fetched.append(show.id)
        return True

    sync._refresh_show_episodes = no_fetch
    monkeypatch.setattr(clock, "today", lambda: date(2026, 11, 24))
    show_id = await watching_show_with_episode_9_due(repo, clock.utc_now().isoformat())
    before = await repo.get_show_by_id(show_id)
    assert (before.aired_episodes, before.next_episode_air_date) == (2, "2026-11-25")

    await sync.refresh_episode_lists()  # still the 24th: nothing moves
    assert (await repo.get_show_by_id(show_id)).aired_episodes == 2

    monkeypatch.setattr(clock, "today", lambda: date(2026, 11, 25))
    await sync.refresh_episode_lists()
    after = await repo.get_show_by_id(show_id)
    assert (after.aired_episodes, after.next_to_watch, after.next_episode_air_date) == (3, "S01E09", "2026-12-02")
    assert fetched == []  # synced within the hour: counted from the stored list alone


async def test_a_show_whose_episode_is_due_is_fetched_again_before_its_20_hours(env, monkeypatch):
    repo, sync = env
    fetched = []

    async def fetch(show):
        fetched.append(show.id)
        return True

    sync._refresh_show_episodes = fetch
    monkeypatch.setattr(clock, "today", lambda: date(2026, 11, 24))
    two_hours_ago = (clock.utc_now() - timedelta(hours=2)).isoformat()
    due = await watching_show_with_episode_9_due(repo, two_hours_ago)
    assert await sync.refresh_episode_lists() == 0  # the 24th: its list is fresh enough
    monkeypatch.setattr(clock, "today", lambda: date(2026, 11, 25))
    assert await sync.refresh_episode_lists() == 1
    assert fetched == [due]
