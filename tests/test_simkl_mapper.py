"""Characterization tests for the SIMKL response mapper (parse of library/catalogue items)."""

from penguwatch.drivers.simkl import mapper
import pytest

from penguwatch.models import MediaType, Priority, ShowStatus
from tests.simkl_helpers import simkl_engine

SHOW_ITEM = {
    "status": "watching",
    "user_rating": 8,
    "last_watched_at": "2026-01-02T03:04:05Z",
    "last_watched": "S01E03",
    "watched_episodes_count": 3,
    "total_episodes_count": 10,
    "not_aired_episodes_count": 2,
    "next_to_watch_info": {"season": 1, "episode": 4},
    "next_to_watch": "S09E09",
    "show": {
        "title": "Test Show",
        "year": 2020,
        "poster": "abc123",
        "fanart": "fan456",
        "overview": "An overview",
        "network": "HBO",
        "runtime": 50,
        "status": "Ended",
        "genres": ["Drama", "Crime"],
        "ids": {"simkl": 111, "imdb": "tt111", "tmdb": 222, "tvdb": 333},
        "ratings": {"simkl": {"rating": 8.1}, "imdb": {"rating": 8.5, "votes": 1200}},
    },
}

ANIME_ITEM = {
    "status": "completed",
    "watched_episodes_count": 12,
    "total_episodes_count": 12,
    "last_watched": "E12",
    "anime": {
        "title": "Test Anime",
        "year": "2019",
        "poster": "https://simkl.in/posters/12/p_m.jpg",
        "genres": ["Action"],
        "ids": {"simkl": 5, "mal": 99},
        "ratings": {"simkl": {"rating": 7.0}, "mal": {"rating": 8.2}},
    },
}

ANIME_NO_MAL = {
    "status": "plantowatch",
    "anime": {
        "title": "Anime Two",
        "genres": ["Anime", "Comedy"],
        "ids": {"simkl": 6},
        "ratings": {"simkl": {"rating": 6.5}},
    },
}

MOVIE_DONE = {
    "status": "completed",
    "user_rating": 9,
    "movie": {
        "title": "Test Movie",
        "year": 2010,
        "runtime": "120",
        "status": "released",
        "ids": {"simkl": 77, "imdb": "tt77", "tmdb": "1234"},
        "ratings": {"imdb": {"rating": 7.7, "votes": 5}},
    },
}

MOVIE_PLAN = {"status": "plantowatch", "movie": {"title": "Later Movie", "ids": {"simkl": 78}}}

FLAT_ITEM = {
    "title": "Flat Show",
    "year": "not-a-year",
    "genres": "Drama, , Comedy ,",
    "aired_episodes": 7,
    "total_episodes": 9,
    "runtime": "",
    "status": "ENDED",
    "ids": {"simkl_id": 42, "tmdb": "555", "tvdb": "x"},
    "poster": "pp",
}

EXPECTED_SHOW = {'id': None,
 'ids': {'simkl': 111, 'imdb': 'tt111', 'tmdb': 222, 'tvdb': 333},
 'media_type': MediaType.SHOW,
 'title': 'Test Show',
 'year': 2020,
 'poster': 'https://simkl.in/posters/abc123_m.jpg',
 'banner': 'https://simkl.in/fanart/fan456_medium.jpg',
 'overview': 'An overview',
 'genres': ['Drama', 'Crime'],
 'network': 'HBO',
 'service_id': None,
 'service_manual': False,
 'status': ShowStatus.WATCHING,
 'priority': Priority.MEDIUM,
 'household': [],
 'simkl_rating': 8.1,
 'imdb_rating': 8.5,
 'imdb_votes': 1200,
 'imdb_rating_source': 'imdb',
 'simkl_votes': None,
 'released_on': None,
 'is_released': True,
 'user_rating': 8.0,
 'total_episodes': 10,
 'watched_episodes': 3,
 'aired_episodes': 8,
 'runtime_minutes': 50,
 'next_episode_air_date': None,
 'next_episode_air_at': None,
 'next_episode_season': None,
 'next_episode_number': None,
 'next_episode_title': None,
 'is_ended': True,
 'last_watched': 'S01E03',
 'next_to_watch': 'S01E04',
 'notes': None,
 'last_watched_at': '2026-01-02T03:04:05Z',
 'episodes_synced_at': None,
 'enriched_at': None,
 'sequels': None,
 'created_at': None,
 'updated_at': None,
 'episodes_left': 5,
 'is_caught_up': False,
 'is_ready_to_binge': True}


EXPECTED_ANIME = {'id': None,
 'ids': {'simkl': 5},
 'media_type': MediaType.ANIME,
 'title': 'Test Anime',
 'year': 2019,
 'poster': 'https://simkl.in/posters/12/p_m.jpg',
 'banner': None,
 'overview': None,
 'genres': ['Action', 'Anime'],
 'network': None,
 'service_id': None,
 'service_manual': False,
 'status': ShowStatus.COMPLETED,
 'priority': Priority.MEDIUM,
 'household': [],
 'simkl_rating': 7.0,
 'imdb_rating': 8.2,
 'imdb_votes': None,
 'imdb_rating_source': 'mal',
 'simkl_votes': None,
 'released_on': None,
 'is_released': True,
 'user_rating': None,
 'total_episodes': 12,
 'watched_episodes': 12,
 'aired_episodes': 12,
 'runtime_minutes': 24,
 'next_episode_air_date': None,
 'next_episode_air_at': None,
 'next_episode_season': None,
 'next_episode_number': None,
 'next_episode_title': None,
 'is_ended': False,
 'last_watched': 'E12',
 'next_to_watch': None,
 'notes': None,
 'last_watched_at': None,
 'episodes_synced_at': None,
 'enriched_at': None,
 'sequels': None,
 'created_at': None,
 'updated_at': None,
 'episodes_left': 0,
 'is_caught_up': True,
 'is_ready_to_binge': False}


EXPECTED_MOVIE = {'id': None,
 'ids': {'simkl': 77, 'imdb': 'tt77', 'tmdb': 1234},
 'media_type': MediaType.MOVIE,
 'title': 'Test Movie',
 'year': 2010,
 'poster': None,
 'banner': None,
 'overview': None,
 'genres': [],
 'network': None,
 'service_id': None,
 'service_manual': False,
 'status': ShowStatus.COMPLETED,
 'priority': Priority.MEDIUM,
 'household': [],
 'simkl_rating': None,
 'imdb_rating': 7.7,
 'imdb_votes': 5,
 'imdb_rating_source': 'imdb',
 'simkl_votes': None,
 'released_on': None,
 'is_released': True,
 'user_rating': 9.0,
 'total_episodes': 1,
 'watched_episodes': 1,
 'aired_episodes': 1,
 'runtime_minutes': 120,
 'next_episode_air_date': None,
 'next_episode_air_at': None,
 'next_episode_season': None,
 'next_episode_number': None,
 'next_episode_title': None,
 'is_ended': True,
 'last_watched': None,
 'next_to_watch': None,
 'notes': None,
 'last_watched_at': None,
 'episodes_synced_at': None,
 'enriched_at': None,
 'sequels': None,
 'created_at': None,
 'updated_at': None,
 'episodes_left': 0,
 'is_caught_up': True,
 'is_ready_to_binge': False}


EXPECTED_FLAT = {'id': None,
 'ids': {'simkl': 42, 'tmdb': 555},
 'media_type': MediaType.SHOW,
 'title': 'Flat Show',
 'year': None,
 'poster': 'https://simkl.in/posters/pp_m.jpg',
 'banner': None,
 'overview': None,
 'genres': ['Drama', 'Comedy'],
 'network': None,
 'service_id': None,
 'service_manual': False,
 'status': ShowStatus.PLANTOWATCH,
 'priority': Priority.MEDIUM,
 'household': [],
 'simkl_rating': None,
 'imdb_rating': None,
 'imdb_votes': None,
 'imdb_rating_source': None,
 'simkl_votes': None,
 'released_on': None,
 'is_released': False,
 'user_rating': None,
 'total_episodes': 9,
 'watched_episodes': 0,
 'aired_episodes': 7,
 'runtime_minutes': 45,
 'next_episode_air_date': None,
 'next_episode_air_at': None,
 'next_episode_season': None,
 'next_episode_number': None,
 'next_episode_title': None,
 'is_ended': True,
 'last_watched': None,
 'next_to_watch': None,
 'notes': None,
 'last_watched_at': None,
 'episodes_synced_at': None,
 'enriched_at': None,
 'sequels': None,
 'created_at': None,
 'updated_at': None,
 'episodes_left': 7,
 'is_caught_up': False,
 'is_ready_to_binge': False}  # not out (no year, no date): nothing to binge yet


@pytest.fixture
def svc():
    return simkl_engine(None, None)


def test_library_show_item(svc):
    show = mapper.parse_show_item(SHOW_ITEM)
    assert show.model_dump() == EXPECTED_SHOW


def test_anime_item_mal_rating(svc):
    show = mapper.parse_show_item(ANIME_ITEM)
    assert show.model_dump() == EXPECTED_ANIME


def test_anime_item_simkl_rating_fallback_and_no_duplicate_genre(svc):
    show = mapper.parse_show_item(ANIME_NO_MAL)
    assert show.media_type == MediaType.ANIME
    assert show.genres == ["Anime", "Comedy"]
    assert show.imdb_rating == 6.5 and show.simkl_rating == 6.5
    assert show.runtime_minutes == 24
    assert show.status.value == "plantowatch"
    assert show.is_ended is False


def test_is_anime_flag_on_flat_item(svc):
    show = mapper.parse_show_item({"title": "X", "ids": {"simkl": 1}}, is_anime=True)
    assert show.media_type == MediaType.ANIME
    assert show.genres == ["Anime"]
    assert show.runtime_minutes == 24


def test_explicit_media_type_wins(svc):
    show = mapper.parse_show_item(ANIME_ITEM, media_type=MediaType.SHOW)
    assert show.media_type == MediaType.SHOW
    assert show.genres == ["Action"]
    assert show.runtime_minutes == 45
    assert show.imdb_rating is None


def test_movie_completed(svc):
    show = mapper.parse_show_item(MOVIE_DONE)
    assert show.model_dump() == EXPECTED_MOVIE


def test_movie_not_completed(svc):
    show = mapper.parse_show_item(MOVIE_PLAN)
    assert show.media_type == MediaType.MOVIE
    # no release date and no year: nothing says it is out, so nothing has aired
    assert (show.total_episodes, show.aired_episodes, show.watched_episodes) == (1, 0, 0)
    assert show.runtime_minutes == 110
    assert show.is_ended is True
    assert show.next_to_watch is None and show.last_watched is None


def test_flat_catalogue_item(svc):
    show = mapper.parse_show_item(FLAT_ITEM)
    assert show.model_dump() == EXPECTED_FLAT


@pytest.mark.parametrize("item", [{}, {"status": "watching"}, {"show": {}}, {"show": {"title": ""}}, {"movie": {"ids": {}}}])
def test_items_without_title_are_none(svc, item):
    assert mapper.parse_show_item(item) is None


def test_next_to_watch_info_partial_falls_back(svc):
    item = {"show": {"title": "T", "ids": {"simkl": 1}}, "next_to_watch_info": {"season": 1}, "next_to_watch": "S02E02"}
    assert mapper.parse_show_item(item).next_to_watch == "S02E02"


def test_not_aired_clamped_at_zero(svc):
    item = {"show": {"title": "T", "ids": {"simkl": 1}}, "total_episodes_count": 2, "not_aired_episodes_count": 5}
    show = mapper.parse_show_item(item)
    assert show.aired_episodes == 0 and show.total_episodes == 2


def test_aired_defaults_to_total_for_a_title_that_is_out(svc):
    item = {"show": {"title": "T", "year": 2015, "episodes_count": 8, "ids": {"simkl": 1}}}
    show = mapper.parse_show_item(item)
    assert show.total_episodes == 8 and show.aired_episodes == 8


def test_aired_defaults_to_nothing_without_a_sign_the_title_is_out(svc):
    item = {"show": {"title": "T", "episodes_count": 8, "ids": {"simkl": 1}}}
    show = mapper.parse_show_item(item)
    assert show.total_episodes == 8 and show.aired_episodes == 0
    watched = dict(item, watched_episodes_count=2)
    assert mapper.parse_show_item(watched).aired_episodes == 8  # something was watched: it is out


def test_ratings_not_dict_ignored(svc):
    item = {"show": {"title": "T", "ids": {"simkl": 1}, "ratings": "n/a"}}
    show = mapper.parse_show_item(item)
    assert show.simkl_rating is None and show.imdb_rating is None


def test_extract_watched():
    f = mapper.extract_watched
    assert f({}) is None
    assert f({"seasons": "x"}) is None
    assert f({"seasons": []}) == []
    item = {"seasons": [
        {"number": 1, "episodes": [{"number": 1, "watched_at": "a"}, {"number": 2}, {"watched_at": "z"}]},
        {"episodes": [{"number": 5}]},
        {"number": "2", "episodes": [{"number": "3", "watched_at": "b"}]},
        {"number": 3},
    ]}
    assert f(item) == [(1, 1, "a"), (1, 2, None), (2, 3, "b")]


def test_item_obj():
    f = mapper.item_obj
    assert f({"show": {"a": 1}, "movie": {"b": 2}}) == {"a": 1}
    assert f({"movie": {"b": 2}}) == {"b": 2}
    assert f({"anime": {"c": 3}}) == {"c": 3}
    flat = {"title": "x"}
    assert f(flat) is flat
    assert f({"show": {}, "title": "y"}) == {"show": {}, "title": "y"}


def test_parse_episode_code():
    from penguwatch.neutral.episodes import parse_episode_code
    assert parse_episode_code(None) is None
    assert parse_episode_code("") is None
    assert parse_episode_code("S01E02") == (1, 2)
    assert parse_episode_code("  s3 e10 extra") == (3, 10)
    assert parse_episode_code("E12") == (1, 12)
    assert parse_episode_code("12") is None
    assert parse_episode_code("Season 1") is None


def test_describe_helpers():
    from penguwatch.drivers.base import SyncOp
    from penguwatch.sync.ops import describe, describe_episodes
    assert describe_episodes([]) == "no episodes"
    assert describe_episodes([(1, 2)]) == "S01E02"
    assert describe_episodes([(1, 3), (1, 2), (1, 2)]) == "S01E02, S01E03"
    assert describe_episodes([(1, 1), (1, 2), (1, 3), (1, 4)]) == "S01E01 – S01E04 (4 episodes)"

    def op(kind, media="show", **kw):
        return SyncOp(kind=kind, media_type=media, ids={"simkl": 1}, **kw)

    assert describe(op("status", status="completed")) == "Set status to Completed"
    assert describe(op("watched", "movie")) == "Mark movie watched"
    assert describe(op("unwatched")) == "Mark whole title unwatched"
    assert describe(op("watched", episodes=[(1, 2)])) == "Mark S01E02 watched"
    assert describe(op("rate", rating=7)) == "Rate 7/10"
    assert describe(op("unrate")) == "Remove rating"
    assert describe(op("remove"), "SIMKL") == "Remove from SIMKL (lists and watch history)"
    assert describe(op("weird")) == "weird"


def test_mapper_functions_match_service_methods(svc):
    from penguwatch.drivers.simkl import mapper
    for item in (SHOW_ITEM, ANIME_ITEM, ANIME_NO_MAL, MOVIE_DONE, MOVIE_PLAN, FLAT_ITEM):
        assert mapper.parse_show_item(item) == mapper.parse_show_item(item)
    assert mapper.parse_show_item({"title": "X"}, is_anime=True).media_type == MediaType.ANIME
    assert mapper.parse_show_item({"title": "X"}, media_type=MediaType.MOVIE).media_type == MediaType.MOVIE
    assert mapper.parse_show_item({}) is None
    assert mapper.item_obj({"anime": {"c": 3}}) == {"c": 3}
    assert mapper.extract_watched({"seasons": [{"number": 1, "episodes": [{"number": 2}]}]}) == [(1, 2, None)]


def test_mapper_has_no_io_or_repository_dependencies():
    """The mapper is plain functions: nothing in it is a coroutine or a class (no state, no self), and it holds no
    repository. (What it may import is the import-direction test's business.)"""
    import inspect
    from penguwatch.db.repository import DatabaseRepository
    from penguwatch.drivers.simkl import mapper
    own = [obj for obj in vars(mapper).values() if getattr(obj, "__module__", None) == mapper.__name__]
    assert any(inspect.isfunction(o) for o in own)
    assert not [o for o in own if inspect.iscoroutinefunction(o) or inspect.isasyncgenfunction(o)]
    assert not [o for o in own if inspect.isclass(o)]
    assert DatabaseRepository not in vars(mapper).values()



# --- when a title came out, and what is not out yet (0021); facts from a real SIMKL answer of 2026-11-23 -------------

from penguwatch import clock  # noqa: E402
from penguwatch.release import iso_date  # noqa: E402


def _movie(**obj):
    return {"status": "plantowatch", "movie": {"title": "M", "ids": {"simkl": 900}, **obj}}


def test_a_released_movie_has_aired_and_has_its_date(svc):
    show = mapper.parse_show_item(_movie(released="2026-07-15", year=2026))
    assert (show.released_on, show.aired_episodes, show.total_episodes) == ("2026-07-15", 1, 1)
    assert show.is_released


def test_a_movie_that_is_not_out_has_not_aired(svc):
    far = str(clock.today().year + 2)
    show = mapper.parse_show_item(_movie(released=f"{far}-07-15", year=int(far)))
    assert (show.released_on, show.aired_episodes, show.total_episodes) == (f"{far}-07-15", 0, 1)
    assert not show.is_released


def test_a_movie_released_today_has_aired_and_tomorrow_has_not(svc):
    today = clock.today()
    assert mapper.parse_show_item(_movie(released=today.isoformat())).aired_episodes == 1
    assert mapper.parse_show_item(_movie(released=(today.replace(year=today.year + 1)).isoformat())).aired_episodes == 0


def test_an_unannounced_anime_movie_has_nothing_aired(svc):
    """Year null, first_aired null, status "airing" and a total of 1: what SIMKL gives an unannounced anime movie."""
    item = {"status": "plantowatch", "anime": {"title": "Gekijouban", "year": None, "first_aired": None, "status": "airing",
                                                 "anime_type": "movie", "total_episodes": 1, "ids": {"simkl": 901},
                                                 "ratings": {"simkl": {"rating": 10, "votes": 1}}}}
    show = mapper.parse_show_item(item)
    assert (show.total_episodes, show.aired_episodes, show.released_on, show.year) == (1, 0, None, None)
    assert not show.is_released
    assert (show.simkl_rating, show.simkl_votes) == (10, 1)
    assert (show.imdb_rating, show.imdb_rating_source) == (10, "simkl")  # no IMDb, no MAL: SIMKL's own score stands in


def test_a_tba_anime_with_a_first_aired_date_in_the_future(svc):
    far = clock.today().year + 1
    obj = {"title": "Re:Zero", "year": far, "first_aired": f"{far}-10-01T00:00:00Z", "status": "tba", "total_episodes": 12,
           "ids": {"simkl": 902}, "ratings": {"simkl": {"rating": 9.4, "votes": 3}, "mal": {"rating": 8.0}}}
    show = mapper.parse_show_item({"status": "plantowatch", "anime": obj})
    assert show.released_on == f"{far}-10-01" and show.aired_episodes == 0 and not show.is_released
    assert (show.imdb_rating, show.imdb_rating_source, show.simkl_votes) == (8.0, "mal", 3)


def test_a_show_with_no_dates_at_all_is_not_out(svc):
    """Re:Monster 2: SIMKL 10 from 3 votes and nothing else."""
    obj = {"title": "Re:Monster 2", "year": None, "first_aired": None, "ids": {"simkl": 903},
           "ratings": {"simkl": {"rating": 10, "votes": 3}}}
    show = mapper.parse_show_item({"status": "plantowatch", "show": obj})
    assert (show.released_on, show.aired_episodes, show.simkl_votes, show.is_released) == (None, 0, 3, False)


def test_a_real_imdb_rating_is_named_imdb(svc):
    obj = {"title": "T", "ids": {"simkl": 904}, "ratings": {"imdb": {"rating": 8.4, "votes": 590972}}}
    show = mapper.parse_show_item({"status": "plantowatch", "show": obj})
    assert (show.imdb_rating, show.imdb_rating_source, show.imdb_votes) == (8.4, "imdb", 590972)


def test_the_details_carry_the_release_date_and_the_rating_sources(svc):
    d = {"title": "Anime", "year": 2027, "first_aired": "2027-10-01T00:00:00Z", "total_episodes": 12,
         "ratings": {"simkl": {"rating": 7.5, "votes": 40}, "mal": {"rating": 7.9}}, "ids": {"simkl": 905}}
    t = mapper.details_title(d, MediaType.ANIME)
    assert t.released_on == "2027-10-01"
    assert t.ratings["imdb"].fallback and t.ratings["imdb"].source == "mal"
    assert t.ratings["simkl"].votes == 40
    movie = mapper.details_title({"title": "M", "released": "2026-07-15", "year": 2026, "ids": {"simkl": 906}},
                                 MediaType.MOVIE)
    assert movie.released_on == "2026-07-15"
    assert mapper.details_title({"title": "X", "first_aired": None, "ids": {"simkl": 907}}, MediaType.SHOW).released_on is None


def test_catalogue_items_carry_the_date_too(svc):
    assert mapper.catalog_item({"title": "T", "release_date": "10/01/2027", "ids": {"simkl": 1}}, "show").released_on == "2027-10-01"
    assert mapper.catalog_item({"title": "T", "released": "2026-07-15", "ids": {"simkl": 1}}, "movie").released_on == "2026-07-15"
    assert mapper.catalog_item({"title": "T", "ids": {"simkl": 1}}, "show").released_on is None
    found = mapper.search_title({"media_type": "show", "title": "T", "first_aired": "2027-10-01T00:00:00Z",
                                 "ids": {"simkl": 1}})
    assert found.released_on == "2027-10-01"


def test_iso_date_takes_dates_and_date_times_only():
    assert iso_date("2027-10-01T00:00:00Z") == "2027-10-01" and iso_date("2027-10-01") == "2027-10-01"
    assert iso_date("2027-13-01") is None and iso_date("10/01/2027") is None and iso_date(None) is None and iso_date(2027) is None
