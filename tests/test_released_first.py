"""Titles that are not out yet come last (0021): the "is it out" rule in Python and SQL, the sorts, Tonight's Pick, the
labels of a stand-in rating, the cards' and the tools' fields, and the release-date backfill."""

import random
import sqlite3
from datetime import date, timedelta

import pytest

from penguwatch import clock, interest, pick
from penguwatch.models import MediaType, Priority, RandomPickFilter, Show, ShowStatus
from penguwatch.ratings import RatingSourceSpec, RatingValue
from penguwatch.release import FIRST_EPISODE_SQL, has_aired, is_out, iso_date, out_first_sql, out_sql

TODAY = date(2026, 11, 23)
YESTERDAY, TOMORROW = "2026-11-22", "2026-11-24"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(clock, "today", lambda: TODAY)


# --- the rule ------------------------------------------------------------------------------------------------------

# (released_on, first_episode_on, aired_episodes, year, out)
RULE = [
    ("2026-11-23", None, 0, None, True),      # released today
    (YESTERDAY, None, 0, None, True),
    (TOMORROW, None, 0, None, False),         # released tomorrow
    (TOMORROW, YESTERDAY, 9, 2020, False),    # a known date beats episodes, aired and the year
    (YESTERDAY, None, 0, 2999, True),         # ... in both directions
    (None, "2026-11-23", 0, None, True),      # no date: an episode that aired today
    (None, YESTERDAY, 0, None, True),
    (None, TOMORROW, 0, None, False),         # only a future episode
    (None, None, 3, 2026, True),              # aired episodes, this year
    (None, None, 3, 2020, True),
    (None, None, 3, 2027, False),             # aired episodes but a year to come
    (None, None, 3, None, False),             # year unknown: not out
    (None, None, 0, 2020, False),             # nothing aired
    (None, None, 0, None, False),
    (None, TOMORROW, 3, 2020, True),          # the year and the count are enough
]


@pytest.mark.parametrize("released_on,first_ep,aired,year,out", RULE)
def test_the_rule_python(released_on, first_ep, aired, year, out):
    assert is_out(released_on, first_ep, aired, year, TODAY) is out


@pytest.mark.parametrize("released_on,first_ep,aired,year,out", RULE)
def test_the_rule_sql_agrees(released_on, first_ep, aired, year, out):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE shows (id INTEGER PRIMARY KEY, released_on TEXT, aired_episodes INTEGER, year INTEGER, "
               "watched_episodes INTEGER DEFAULT 0)")
    db.execute("CREATE TABLE episodes (show_id INTEGER, air_date TEXT, air_at TEXT)")
    db.execute("INSERT INTO shows (id, released_on, aired_episodes, year) VALUES (1, ?, ?, ?)", (released_on, aired, year))
    if first_ep:
        db.execute("INSERT INTO episodes VALUES (1, ?, NULL)", (first_ep,))
        db.execute("INSERT INTO episodes VALUES (1, '2999-01-01', NULL)")
    db.execute("INSERT INTO episodes VALUES (1, NULL, NULL)")
    db.execute("INSERT INTO episodes VALUES (1, '', NULL)")  # a blank date is no date
    sql, params = out_sql(TODAY)
    assert bool(db.execute(f"SELECT {sql} FROM shows s", params).fetchone()[0]) is out
    first, first_params = out_first_sql(TODAY)
    assert db.execute(f"SELECT {first} FROM shows s", first_params).fetchone()[0] == (0 if out else 1)
    assert db.execute(f"SELECT {FIRST_EPISODE_SQL} FROM shows s").fetchone()[0] == first_ep


# (released_on, watched_episodes, out): a watched episode is evidence when no release date is known
WATCHED = [(None, 5, True), (None, 0, False), (TOMORROW, 5, False), (YESTERDAY, 0, True)]


@pytest.mark.parametrize("released_on,watched,out", WATCHED)
def test_a_watched_episode_makes_an_undated_title_out(released_on, watched, out):
    # e.g. a title added by hand with no year: 12 aired, 5 watched
    assert is_out(released_on, None, 12, None, TODAY, watched) is out
    assert Show(title="Hand-added", released_on=released_on, aired_episodes=12, watched_episodes=watched).is_released is out
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE shows (id INTEGER PRIMARY KEY, released_on TEXT, aired_episodes INTEGER, year INTEGER, "
               "watched_episodes INTEGER)")
    db.execute("CREATE TABLE episodes (show_id INTEGER, air_date TEXT, air_at TEXT)")
    db.execute("INSERT INTO shows VALUES (1, ?, 12, NULL, ?)", (released_on, watched))
    sql, params = out_sql(TODAY)
    assert bool(db.execute(f"SELECT {sql} FROM shows s", params).fetchone()[0]) is out


def test_has_aired_needs_evidence():
    assert has_aired("2026-11-23", None, None, TODAY) and not has_aired(TOMORROW, YESTERDAY, 2000, TODAY)
    assert has_aired(None, YESTERDAY, None, TODAY) and not has_aired(None, TOMORROW, None, TODAY)
    assert has_aired(None, None, 2025, TODAY)
    assert not has_aired(None, None, 2026, TODAY) and not has_aired(None, None, None, TODAY)


def test_the_show_model_applies_the_rule_with_todays_date(monkeypatch):
    show = Show(title="X", released_on="2026-11-24")
    assert not show.is_released and show.model_dump(mode="json")["is_released"] is False
    monkeypatch.setattr(clock, "today", lambda: date(2026, 11, 24))
    assert show.is_released
    assert Show(title="Y", aired_episodes=2, year=2020).is_released
    assert Show(title="Z", first_episode_on=YESTERDAY).is_released
    assert "first_episode_on" not in Show(title="Z", first_episode_on=YESTERDAY).model_dump()


def test_a_title_that_is_not_out_is_never_ready_to_binge():
    # The live case: an unannounced anime movie whose catalogue said 1 of 1 aired, no date, no year
    unannounced = Show(title="Beyond", media_type=MediaType.ANIME, total_episodes=1, aired_episodes=1)
    assert not unannounced.is_released and not unannounced.is_ready_to_binge
    out = Show(title="Out", media_type=MediaType.ANIME, total_episodes=1, aired_episodes=1, released_on=YESTERDAY)
    assert out.is_released and out.is_ready_to_binge


def test_iso_date():
    assert iso_date("2027-10-01T00:00:00Z") == "2027-10-01" and iso_date("nope") is None


# --- sorts ---------------------------------------------------------------------------------------------------------

async def _add(repo, key, title, imdb=None, simkl=None, released_on=None, priority=Priority.MEDIUM, aired=0, year=None,
               **kw):
    return await repo.upsert_show(Show(ids={"simkl": key}, title=title, imdb_rating=imdb, simkl_rating=simkl,
                                       released_on=released_on, priority=priority, aired_episodes=aired, year=year, **kw))


async def mix(repo):
    """Out and not-out titles, the not-out ones with the highest ratings (a few voters' hype)."""
    await _add(repo, 1, "Hype Unannounced", imdb=10.0, simkl=10.0)                     # nothing known: not out
    await _add(repo, 2, "Hype Future", imdb=9.9, simkl=9.9, released_on=TOMORROW)      # dated, not yet
    await _add(repo, 3, "Solid Old", imdb=8.0, simkl=7.0, released_on="2020-01-01")
    await _add(repo, 4, "Good Aired", imdb=8.5, simkl=8.5, aired=8, year=2024)         # out by aired + year
    await _add(repo, 5, "Unrated Out", released_on=YESTERDAY)
    await _add(repo, 6, "Out Today", imdb=6.0, simkl=9.0, released_on="2026-11-23")


@pytest.mark.asyncio
async def test_every_rating_sort_puts_titles_not_out_after_those_that_are(repo):
    await mix(repo)
    out_first = ["Good Aired", "Solid Old", "Out Today", "Unrated Out"]  # by IMDb, then title
    for sort in ("imdb", "rating:imdb"):
        titles = [s.title for s in await repo.get_shows(sort_by=sort)]
        # inside each group the existing order: the hype titles keep theirs (10.0 before 9.9) but come last
        assert titles == [*out_first, "Hype Unannounced", "Hype Future"], sort
    simkl = [s.title for s in await repo.get_shows(sort_by="simkl")]
    assert simkl == ["Out Today", "Good Aired", "Solid Old", "Unrated Out", "Hype Unannounced", "Hype Future"]
    assert [s.title for s in await repo.get_shows(sort_by="rating:simkl")] == simkl


@pytest.mark.asyncio
async def test_a_custom_source_sort_puts_titles_not_out_last(repo):
    await mix(repo)
    await repo.create_rating_source(RatingSourceSpec(id="mine", name="Mine", label="MN", scale_max=10))
    by_title = {s.title: s.id for s in await repo.get_shows()}
    await repo.set_title_ratings("mine", {by_title["Hype Future"]: RatingValue(value=9.0),
                                          by_title["Solid Old"]: RatingValue(value=5.0),
                                          by_title["Out Today"]: RatingValue(value=7.0)}, events="none")
    titles = [s.title for s in await repo.get_shows(sort_by="rating:mine")]
    # rated titles that are out, then the unrated ones that are out (by title), then the titles not out (rated first)
    assert titles == ["Out Today", "Solid Old", "Good Aired", "Unrated Out", "Hype Future", "Hype Unannounced"]


@pytest.mark.asyncio
async def test_the_priority_sort_puts_titles_that_are_out_first_within_a_priority(repo):
    await _add(repo, 1, "High Unreleased", imdb=10.0, priority=Priority.HIGH)
    await _add(repo, 2, "High Out", imdb=7.0, priority=Priority.HIGH, released_on="2020-01-01")
    await _add(repo, 3, "Medium Out", imdb=9.0, priority=Priority.MEDIUM, released_on="2020-01-01")
    await _add(repo, 4, "Medium Unreleased", imdb=10.0, priority=Priority.MEDIUM, released_on=TOMORROW)
    titles = [s.title for s in await repo.get_shows()]
    assert titles == ["High Out", "High Unreleased", "Medium Out", "Medium Unreleased"]


@pytest.mark.asyncio
async def test_my_rating_title_and_recent_sorts_are_left_alone(repo):
    await _add(repo, 1, "B Unreleased", imdb=10.0, user_rating=9.0)
    await _add(repo, 2, "A Out", imdb=5.0, released_on="2020-01-01", user_rating=3.0)
    assert [s.title for s in await repo.get_shows(sort_by="my_rating")] == ["B Unreleased", "A Out"]
    assert [s.title for s in await repo.get_shows(sort_by="title")] == ["A Out", "B Unreleased"]


@pytest.mark.asyncio
async def test_an_aired_episode_makes_a_title_out_and_the_date_follows_the_day(repo, monkeypatch):
    sid = await _add(repo, 1, "Has Episodes", imdb=7.0)
    await _add(repo, 2, "Other", imdb=8.0, released_on="2020-01-01")
    await repo.upsert_episode_list(sid, [{"season": 1, "number": 1, "air_date": TOMORROW}])
    assert [s.title for s in await repo.get_shows(sort_by="imdb")] == ["Other", "Has Episodes"]
    assert not (await repo.get_show_by_id(sid)).is_released
    monkeypatch.setattr(clock, "today", lambda: date(2026, 11, 24))  # the next day: the cached parse is not stale
    assert [s.title for s in await repo.get_shows(sort_by="imdb")] == ["Other", "Has Episodes"]
    assert (await repo.get_show_by_id(sid)).is_released
    assert [s for s in await repo.get_shows() if s.id == sid][0].is_released


@pytest.mark.asyncio
async def test_interest_sort_puts_titles_not_out_last(container):
    from penguwatch.api.shows import _rank_by_interest
    repo = container.repository
    await _add(repo, 1, "Hype", imdb=10.0, imdb_votes=3, priority=Priority.HIGH)
    await _add(repo, 2, "Fine", imdb=7.0, imdb_votes=50000, released_on="2020-01-01")
    ranked = await _rank_by_interest(repo, await repo.get_shows(), 2)
    assert [s.title for s in ranked] == ["Fine", "Hype"]
    assert ranked[1].interest_score > ranked[0].interest_score  # on score alone the hype title would lead


# --- Tonight's Pick ------------------------------------------------------------------------------------------------

def test_the_pick_never_chooses_a_title_that_is_not_out():
    shows = [Show(id=1, title="Not Out", imdb_rating=10, status=ShowStatus.PLANTOWATCH, priority=Priority.HIGH),
             Show(id=2, title="Future", imdb_rating=10, released_on=TOMORROW, aired_episodes=0),
             Show(id=3, title="Out", imdb_rating=6, released_on=YESTERDAY, aired_episodes=0),
             Show(id=4, title="Out Movie", media_type=MediaType.MOVIE, aired_episodes=1, year=2020)]
    for seed in range(30):
        chosen = pick.pick(shows, RandomPickFilter(only_active_services=False), rng=random.Random(seed))
        assert chosen["result"].title in ("Out", "Out Movie") and chosen["total_matching"] == 2
    only_unreleased = pick.pick(shows[:2], RandomPickFilter(only_active_services=False))
    assert only_unreleased["result"] is None


# --- labels of a stand-in rating -----------------------------------------------------------------------------------

def test_the_reason_text_names_the_source_of_the_rating():
    base = dict(title="A", imdb_rating=8.2, media_type=MediaType.ANIME)
    profile = interest.build_profile([])
    reason = lambda **kw: interest.score(Show(**base, **kw), profile)[1][0]  # noqa: E731
    assert reason() == "IMDb 8.2"
    assert reason(imdb_rating_source="imdb", imdb_votes=1500) == "IMDb 8.2 (1K votes)"
    assert reason(imdb_rating_source="mal") == "MAL 8.2"
    assert reason(imdb_rating_source="simkl") == "SIMKL 8.2"


# --- the cards, the API and the tools ------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_the_api_and_the_cards_carry_the_release_fields(container):
    from httpx import ASGITransport, AsyncClient
    from penguwatch.main import app
    repo = container.repository
    await _add(repo, 1, "Later", imdb=9.0, released_on="2027-10-01", year=2027, imdb_rating_source="mal")
    await _add(repo, 2, "Now", imdb=8.0, released_on="2020-01-01", year=2020, imdb_rating_source="imdb")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        full = {s["title"]: s for s in (await ac.get("/api/shows", params={"sort_by": "imdb"})).json()}
        card = {s["title"]: s for s in (await ac.get("/api/shows", params={"sort_by": "imdb", "view": "card"})).json()}
        listed = [s["title"] for s in (await ac.get("/api/shows", params={"sort_by": "rating:imdb"})).json()]
        one = (await ac.get(f"/api/shows/{full['Later']['id']}")).json()
    assert listed == ["Now", "Later"]
    for shows in (full, card):
        assert (shows["Later"]["is_released"], shows["Later"]["released_on"], shows["Later"]["imdb_rating_source"]) == (
            False, "2027-10-01", "mal")
        assert (shows["Now"]["is_released"], shows["Now"]["imdb_rating_source"]) == (True, "imdb")
    assert one["is_released"] is False and "first_episode_on" not in one


def test_a_title_created_from_details_gets_its_release_date_and_aired_count():
    from penguwatch import library
    from penguwatch.drivers.simkl.mapper import details_title
    from penguwatch.models import ShowCreateRequest
    request = ShowCreateRequest(title="Sequel", media_type=MediaType.ANIME)
    future = {"title": "Sequel", "year": 2027, "first_aired": "2027-10-01T00:00:00Z", "total_episodes": 12,
              "ratings": {"simkl": {"rating": 10, "votes": 3}, "mal": {"rating": 8.3}}, "ids": {"simkl": 5}}
    merged = library.merge_details(request, details_title(future, MediaType.ANIME), MediaType.ANIME)
    show = library.assemble_show(request, merged, ids={"simkl": 5}, media_type=MediaType.ANIME, service_id=None,
                                 network=None)
    assert (show.released_on, show.total_episodes, show.aired_episodes) == ("2027-10-01", 12, 0)
    assert (show.imdb_rating, show.imdb_rating_source, show.simkl_votes) == (8.3, "mal", 3)
    past = dict(future, year=2020, first_aired="2020-04-01T00:00:00Z")
    merged = library.merge_details(request, details_title(past, MediaType.ANIME), MediaType.ANIME)
    assert (merged.released_on, merged.aired_episodes) == ("2020-04-01", 12)


def test_a_movie_has_aired_only_once_it_is_out():
    from penguwatch import library
    from penguwatch.drivers.simkl.mapper import details_title
    from penguwatch.models import ShowCreateRequest
    request = ShowCreateRequest(title="Film", media_type=MediaType.MOVIE)

    def built(**record):
        details = details_title({"title": "Film", "ids": {"simkl": 9}, **record}, MediaType.MOVIE) if record else None
        merged = library.merge_details(request, details, MediaType.MOVIE)
        return library.assemble_show(request, merged, ids={}, media_type=MediaType.MOVIE, service_id=None, network=None)

    assert built(released="2026-11-23").aired_episodes == 1       # out today
    assert built(released="2026-11-24").aired_episodes == 0       # tomorrow
    assert built(year=2026).aired_episodes == 0                   # this year, no date
    assert built(year=2025).aired_episodes == 1
    assert built().aired_episodes == 1                            # typed in by hand: taken as out
    assert built(released="2026-11-24").total_episodes == 1


# --- the release-date backfill -------------------------------------------------------------------------------------

from tests.test_simkl_politeness import add_shows, env, no_spacing  # noqa: E402,F401  (fixtures + helper)


@pytest.mark.asyncio
async def test_the_backfill_dates_titles_not_out_first_then_plan_to_watch(env, no_spacing, monkeypatch):  # noqa: F811
    repo, client, sync = env
    fresh = clock.utc_now().isoformat()
    out = await add_shows(repo, 1, first_id=100, status=ShowStatus.WATCHING, aired_episodes=5, year=2020)
    plan = await add_shows(repo, 1, first_id=200, status=ShowStatus.PLANTOWATCH, aired_episodes=5, year=2020)
    not_out = await add_shows(repo, 1, first_id=300, status=ShowStatus.COMPLETED)
    for sid in out + plan + not_out:  # all freshly enriched: only the missing date makes them due
        await repo.update_show_fields(sid, {"enriched_at": fresh})
    asked = []

    async def get_details(media, simkl_id):
        asked.append(simkl_id)
        return {"first_aired": "2027-10-01T00:00:00Z", "total_episodes": 12} if simkl_id == 300 else \
            {"first_aired": "2020-01-01T00:00:00Z"}

    client.get_details = get_details
    assert await sync.enrich_titles(limit=25) == 3
    assert asked == [300, 200, 100]  # not out, then Plan to Watch, then the rest
    for sid, day in ((not_out[0], "2027-10-01"), (plan[0], "2020-01-01"), (out[0], "2020-01-01")):
        assert (await repo.get_show_by_id(sid)).released_on == day
    assert await sync.enrich_titles(limit=25) == 0  # dated: nothing more to ask


@pytest.mark.asyncio
async def test_a_title_the_catalogue_cannot_date_is_asked_again_after_a_day_or_a_week(env, no_spacing, monkeypatch):  # noqa: F811
    repo, client, sync = env
    holder = {"t": clock.utc_now()}
    monkeypatch.setattr(clock, "utc_now", lambda: holder["t"])
    fresh = holder["t"].isoformat()
    unannounced = await add_shows(repo, 1, first_id=400, status=ShowStatus.PLANTOWATCH)
    old = await add_shows(repo, 1, first_id=500, status=ShowStatus.PLANTOWATCH, aired_episodes=3, year=2001)
    for sid in unannounced + old:
        await repo.update_show_fields(sid, {"enriched_at": fresh})
    asked = []

    async def get_details(media, simkl_id):
        asked.append(simkl_id)
        return {"overview": "x"}  # no date, ever

    client.get_details = get_details
    assert await sync.enrich_titles(limit=25) == 2 and sorted(asked) == [400, 500]
    assert await sync.enrich_titles(limit=25) == 0
    holder["t"] += timedelta(hours=25)
    assert await sync.enrich_titles(limit=25) == 1 and asked[-1] == 400  # looks unreleased: a day
    holder["t"] += timedelta(days=7)
    assert await sync.enrich_titles(limit=25) >= 1 and 500 in asked[2:]  # looks out: a week


@pytest.mark.asyncio
async def test_an_unannounced_title_loses_the_aired_count_it_never_had(env, no_spacing):  # noqa: F811
    repo, client, sync = env
    fresh = clock.utc_now().isoformat()
    ghost = await add_shows(repo, 1, first_id=600, total_episodes=1, aired_episodes=1, media_type=MediaType.ANIME)
    watched = await add_shows(repo, 1, first_id=700, total_episodes=1, aired_episodes=1, watched_episodes=1,
                              media_type=MediaType.ANIME)
    movie = await add_shows(repo, 1, first_id=800, total_episodes=1, aired_episodes=1, media_type=MediaType.MOVIE,
                            year=2020)
    for sid in ghost + watched + movie:
        await repo.update_show_fields(sid, {"enriched_at": fresh})

    async def get_details(media, simkl_id):
        return {"status": "airing", "total_episodes": 1, "year": None} if simkl_id != 800 else {"overview": "x"}

    client.get_details = get_details
    await sync.enrich_titles(limit=25)
    assert (await repo.get_show_by_id(ghost[0])).aired_episodes == 0 and not (await repo.get_show_by_id(ghost[0])).is_released
    assert (await repo.get_show_by_id(watched[0])).aired_episodes == 1  # something was watched: it is out
    assert (await repo.get_show_by_id(movie[0])).aired_episodes == 1    # a movie of 2020 with no date: left alone


def test_the_optimizer_previews_titles_that_are_out_before_those_that_are_not():
    from penguwatch.optimizer.engine import SubscriptionOptimizer
    shows = [Show(id=1, title="Hype", imdb_rating=10), Show(id=2, title="Fine", imdb_rating=7, released_on=YESTERDAY)]
    assert [s.title for s in SubscriptionOptimizer._order_shows(shows, None)] == ["Fine", "Hype"]
    assert [s.title for s in SubscriptionOptimizer._order_shows(shows, {1: 90, 2: 40})] == ["Fine", "Hype"]


# --- GET /api/shows?released= (Library's "Hide not out yet") --------------------------------------------------------

async def _released_mix(repo):
    await _add(repo, 1, "Out Watching", released_on="2020-01-01", status=ShowStatus.WATCHING, imdb=7.0)
    await _add(repo, 2, "Out Plan", released_on=YESTERDAY, status=ShowStatus.PLANTOWATCH, imdb=8.0)
    await _add(repo, 3, "Later Plan", released_on=TOMORROW, status=ShowStatus.PLANTOWATCH, imdb=9.5)
    await _add(repo, 4, "Unannounced Plan", status=ShowStatus.PLANTOWATCH, imdb=9.9)
    await _add(repo, 5, "Later Watching", released_on="2999-01-01", status=ShowStatus.WATCHING, imdb=6.0)
    await _add(repo, 6, "Aired Out", aired=8, year=2024, status=ShowStatus.PLANTOWATCH, imdb=5.0)


@pytest.mark.asyncio
async def test_the_api_released_option_true_false_and_absent(container):
    from httpx import ASGITransport, AsyncClient
    from penguwatch.main import app
    await _released_mix(container.repository)

    async def titles(**params):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            res = await ac.get("/api/shows", params={"sort_by": "title", **params})
        assert res.status_code == 200, res.text
        return [s["title"] for s in res.json()]

    assert await titles() == ["Aired Out", "Later Plan", "Later Watching", "Out Plan", "Out Watching", "Unannounced Plan"]
    assert await titles(released="true") == ["Aired Out", "Out Plan", "Out Watching"]
    assert await titles(released="false") == ["Later Plan", "Later Watching", "Unannounced Plan"]
    # with a status, and with a sort and the card view
    assert await titles(released="true", status="plantowatch") == ["Aired Out", "Out Plan"]
    assert await titles(released="false", status="plantowatch") == ["Later Plan", "Unannounced Plan"]
    assert await titles(released="true", status="plantowatch", sort_by="imdb") == ["Out Plan", "Aired Out"]
    assert await titles(released="false", status="watching", view="card") == ["Later Watching"]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        assert (await ac.get("/api/shows", params={"released": "maybe"})).status_code == 422


@pytest.mark.asyncio
async def test_the_repository_released_filter_is_sql_and_matches_is_released(repo):
    await _released_mix(repo)
    every = await repo.get_shows()
    out = {s.title for s in await repo.get_shows(released=True)}
    not_out = {s.title for s in await repo.get_shows(released=False)}
    assert out == {s.title for s in every if s.is_released} and not_out == {s.title for s in every if not s.is_released}
    assert out | not_out == {s.title for s in every} and not out & not_out


@pytest.mark.asyncio
async def test_up_next_can_leave_out_titles_not_out(repo):
    await _add(repo, 1, "Out Watching", released_on="2020-01-01", status=ShowStatus.WATCHING)
    await _add(repo, 2, "Later Watching", released_on=TOMORROW, status=ShowStatus.WATCHING)
    titles = lambda rows: sorted(e["title"] for e in rows)  # noqa: E731
    assert titles(await repo.get_up_next()) == ["Later Watching", "Out Watching"]
    assert titles(await repo.get_up_next(released=True)) == ["Out Watching"]
    assert titles(await repo.get_up_next(released=False)) == ["Later Watching"]
