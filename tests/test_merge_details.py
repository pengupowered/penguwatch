"""Pins what enrichment persists from SIMKL details, branch by branch.

The same CASES table drives two tests: one through `enrich_titles` (the fields
handed to `store_details`) and one directly against the pure merge (`merge_details` below: the SIMKL driver's
details as a neutral Title, then the engine's `merge_title`).
"""

import json

import pytest

from penguwatch.models import Show, MediaType
from penguwatch.drivers.simkl.client import poster_url, fanart_url
from penguwatch.drivers.simkl.mapper import details_title
from penguwatch.sync.titles import merge_title

POSTER = poster_url("12/abcdef")
BANNER = fanart_url("34/fedcba")

ANIME = {"media_type": MediaType.ANIME}
MOVIE = {"media_type": MediaType.MOVIE}
REL = {"relation_type": "sequel", "is_direct": True, "anime_type": "tv", "title": "S2", "en_title": "Season 2",
       "year": 2025, "poster": "99/zz", "ids": {"simkl": 777}}

# id -> (show kwargs, details, expected fields beyond enriched_at/service_id)
CASES = {
    "network": ({}, {"network": "HBO"}, {"network": "HBO"}),
    "overview_when_missing": ({}, {"overview": "Plot"}, {"overview": "Plot"}),
    "overview_kept_when_present": ({"overview": "Mine"}, {"overview": "Plot"}, {}),
    "banner_when_missing": ({}, {"fanart": "34/fedcba"}, {"banner": BANNER}),
    "banner_kept_when_present": ({"banner": "x"}, {"fanart": "34/fedcba"}, {}),
    "poster_when_missing": ({}, {"poster": "12/abcdef"}, {"poster": POSTER}),
    "poster_kept_when_present": ({"poster": "x"}, {"poster": "12/abcdef"}, {}),
    "runtime": ({}, {"runtime": "52"}, {"runtime_minutes": 52}),
    "runtime_invalid_ignored": ({}, {"runtime": "n/a"}, {}),
    "runtime_zero_ignored": ({}, {"runtime": 0}, {}),
    "status_ended": ({}, {"status": "Ended"}, {"is_ended": 1}),
    "status_running": ({}, {"status": "returning"}, {"is_ended": 0}),
    "status_ignored_for_movie": (MOVIE, {"status": "ended"}, {}),
    # details give a total, not what has aired: every episode counts only for a title that is out (0021)
    "total_episodes_when_zero": ({}, {"total_episodes": 12}, {"total_episodes": 12}),
    "total_episodes_when_zero_and_out": (
        {}, {"total_episodes": 12, "first_aired": "2020-01-01T00:00:00Z"},
        {"released_on": "2020-01-01", "total_episodes": 12, "aired_episodes": 12}),
    "total_episodes_when_zero_and_not_out": (
        {}, {"total_episodes": 12, "first_aired": "2999-01-01T00:00:00Z"},
        {"released_on": "2999-01-01", "total_episodes": 12}),
    "total_episodes_when_zero_and_year_past": ({"year": 2010}, {"total_episodes": 12},
                                               {"total_episodes": 12, "aired_episodes": 12}),
    "released_on_from_first_aired": ({}, {"first_aired": "2027-10-01T00:00:00Z"}, {"released_on": "2027-10-01"}),
    "released_on_from_movie_released": (MOVIE, {"released": "2020-07-15"},
                                        {"released_on": "2020-07-15", "aired_episodes": 1}),
    "unannounced_clears_unwatched_aired": (
        {"total_episodes": 1, "aired_episodes": 1}, {"status": "airing", "total_episodes": 1},
        {"is_ended": 0, "aired_episodes": 0}),
    "unannounced_keeps_watched_aired": (
        {"total_episodes": 1, "aired_episodes": 1, "watched_episodes": 1}, {"status": "airing", "total_episodes": 1},
        {"is_ended": 0}),
    "movie_out_aired_one": (dict(MOVIE, total_episodes=1), {"released": "2020-07-15"},
                            {"released_on": "2020-07-15", "aired_episodes": 1}),
    "movie_unreleased_aired_zero": (dict(MOVIE, total_episodes=1, aired_episodes=1), {"released": "2999-07-15"},
                                    {"released_on": "2999-07-15", "aired_episodes": 0}),
    "total_episodes_kept_when_known": ({"total_episodes": 8}, {"total_episodes": 12}, {}),
    "genres_list_merged": ({"genres": ["Drama"]}, {"genres": ["Sci-Fi", "Drama"]},
                           {"genres_json": json.dumps(["Drama", "Sci-Fi"])}),
    "genres_string_keeps_empty_pieces": ({"genres": ["Drama"]}, {"genres": "Sci-Fi, Mystery, "},
                                         {"genres_json": json.dumps(["Drama", "Sci-Fi", "Mystery", ""])}),
    "genres_empty_ignored": ({}, {"genres": ""}, {}),
    "ids_fill_missing": ({}, {"ids": {"imdb": "tt1", "tmdb": 2, "tvdb": 3}},
                         {"ids": {"imdb": "tt1", "tmdb": 2, "tvdb": 3}}),
    "ids_not_overwritten": ({"ids": {"imdb": "tt0", "tmdb": 20}}, {"ids": {"imdb": "tt1", "tmdb": 2, "tvdb": 3}},
                            {"ids": {"tvdb": 3}}),
    "imdb_rating_and_votes": ({}, {"ratings": {"imdb": {"rating": 8.4, "votes": 1200}}},
                              {"imdb_rating": 8.4, "imdb_votes": 1200, "imdb_rating_source": "imdb"}),
    "simkl_rating": ({}, {"ratings": {"simkl": {"rating": 7.9}}}, {"simkl_rating": 7.9, "simkl_votes": None}),
    "simkl_rating_and_votes": ({}, {"ratings": {"simkl": {"rating": 10, "votes": 3}}},
                               {"simkl_rating": 10, "simkl_votes": 3}),
    "mal_fallback_for_anime": (ANIME, {"ratings": {"mal": {"rating": 8.1}}},
                               {"imdb_rating": 8.1, "imdb_rating_source": "mal", "sequels_json": "[]"}),
    "mal_replaces_an_earlier_stand_in": (
        dict(ANIME, imdb_rating=7.0, imdb_rating_source="simkl"), {"ratings": {"mal": {"rating": 8.1}}},
        {"imdb_rating": 8.1, "imdb_rating_source": "mal", "sequels_json": "[]"}),
    "mal_names_a_stand_in_stored_before_0021": (
        dict(ANIME, imdb_rating=8.1), {"ratings": {"mal": {"rating": 8.1}}},
        {"imdb_rating": 8.1, "imdb_rating_source": "mal", "sequels_json": "[]"}),
    # an unlabelled value without votes is a stand-in whatever it is now: the newest one replaces it (the score moved)
    "mal_replaces_an_unlabelled_stand_in_that_moved": (
        dict(ANIME, imdb_rating=9.0), {"ratings": {"mal": {"rating": 7.3}}},
        {"imdb_rating": 7.3, "imdb_rating_source": "mal", "sequels_json": "[]"}),
    # a score with votes is a real IMDb one: never relabelled, not even when MAL gives the same number
    "mal_never_relabels_a_voted_value_equal_to_it": (
        dict(ANIME, imdb_rating=8.1, imdb_votes=50), {"ratings": {"mal": {"rating": 8.1}}}, {"sequels_json": "[]"}),
    "mal_skipped_for_a_labelled_imdb_value": (
        dict(ANIME, imdb_rating=6.5, imdb_rating_source="imdb"), {"ratings": {"mal": {"rating": 8.1}}},
        {"sequels_json": "[]"}),
    # no MAL score: an unlabelled stand-in becomes SIMKL's current score, named; a named SIMKL one follows it
    "simkl_replaces_an_unlabelled_stand_in_without_mal": (
        dict(ANIME, imdb_rating=10.0), {"ratings": {"simkl": {"rating": 9.0, "votes": 3}}},
        {"imdb_rating": 9.0, "imdb_rating_source": "simkl", "simkl_rating": 9.0, "simkl_votes": 3,
         "sequels_json": "[]"}),
    "simkl_stand_in_follows_simkl": (
        dict(ANIME, imdb_rating=7.0, imdb_rating_source="simkl"), {"ratings": {"simkl": {"rating": 8.0}}},
        {"imdb_rating": 8.0, "imdb_rating_source": "simkl", "simkl_rating": 8.0, "simkl_votes": None,
         "sequels_json": "[]"}),
    "mal_stand_in_kept_when_only_simkl_given": (
        dict(ANIME, imdb_rating=7.0, imdb_rating_source="mal"), {"ratings": {"simkl": {"rating": 8.0}}},
        {"simkl_rating": 8.0, "simkl_votes": None, "sequels_json": "[]"}),
    "simkl_never_replaces_a_voted_value": (
        dict(ANIME, imdb_rating=7.0, imdb_votes=40), {"ratings": {"simkl": {"rating": 8.0}}},
        {"simkl_rating": 8.0, "simkl_votes": None, "sequels_json": "[]"}),
    "simkl_never_replaces_a_labelled_imdb_value": (
        dict(ANIME, imdb_rating=7.0, imdb_rating_source="imdb"), {"ratings": {"simkl": {"rating": 8.0}}},
        {"simkl_rating": 8.0, "simkl_votes": None, "sequels_json": "[]"}),
    # nobody gives a score any more: an unlabelled stand-in is cleared; a labelled or voted value stays
    "unlabelled_stand_in_cleared_when_no_score_given": (
        dict(ANIME, imdb_rating=10.0), {"network": "X"},
        {"network": "X", "imdb_rating": None, "imdb_rating_source": None, "sequels_json": "[]"}),
    "voted_value_kept_when_no_score_given": (
        dict(ANIME, imdb_rating=7.0, imdb_votes=40), {"network": "X"}, {"network": "X", "sequels_json": "[]"}),
    "labelled_stand_in_kept_when_no_score_given": (
        dict(ANIME, imdb_rating=7.0, imdb_rating_source="mal"), {"network": "X"},
        {"network": "X", "sequels_json": "[]"}),
    "unlabelled_value_of_a_non_anime_kept": (
        {"imdb_rating": 7.0}, {"ratings": {"simkl": {"rating": 8.0}}}, {"simkl_rating": 8.0, "simkl_votes": None}),
    "mal_skipped_when_imdb_present": (
        ANIME, {"ratings": {"imdb": {"rating": 7.0, "votes": 5}, "mal": {"rating": 8.1}}},
        {"imdb_rating": 7.0, "imdb_votes": 5, "imdb_rating_source": "imdb", "sequels_json": "[]"}),
    "mal_skipped_when_show_has_imdb_rating": (
        dict(ANIME, imdb_rating=6.5, imdb_votes=10), {"ratings": {"mal": {"rating": 8.1}}}, {"sequels_json": "[]"}),
    "mal_ignored_for_non_anime": ({}, {"ratings": {"mal": {"rating": 8.1}}}, {}),
    "anime_sequels": (
        ANIME, {"relations": [REL]},
        {"sequels_json": json.dumps([{"ids": {"simkl": 777}, "title": "Season 2", "year": 2025,
                                      "poster": poster_url("99/zz"), "anime_type": "tv"}])}),
    "details_missing": ({}, {}, {}),
    "details_missing_anime": (ANIME, {}, {}),
}


@pytest.fixture
async def env(make_sync_env):
    return await make_sync_env("enrich.db", retry0=False)


async def _enrich(env, kwargs, details, monkeypatch=None):
    """Runs enrich_titles for one stored show; returns the fields it stores (store_details: the columns, written with
    the ratings and other names in one transaction)."""
    repo, client, sync = env
    kwargs = {**kwargs, "ids": {"simkl": 4242, **kwargs.get("ids", {})}}
    sid = await repo.upsert_show(Show(title="T", service_manual=True, **kwargs))
    calls = []
    real = repo.store_details

    async def spy(show_id, fields, ratings, names):
        calls.append((show_id, dict(fields)))
        await real(show_id, fields, ratings, names)

    async def get_details(media, simkl_id):
        if isinstance(details, Exception):
            raise details
        return details

    repo.store_details = spy
    client.get_details = get_details
    assert await sync.enrich_titles([sid]) == 1
    assert len(calls) == 1 and calls[0][0] == sid
    return calls[0][1]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(CASES))
async def test_enrich_titles_persists_fields(env, name):
    kwargs, details, expected = CASES[name]
    fields = await _enrich(env, kwargs, details)
    assert fields.pop("enriched_at")
    assert fields == expected


@pytest.mark.asyncio
async def test_enrich_titles_details_error_still_stamps_enriched_at(env):
    fields = await _enrich(env, {}, RuntimeError("boom"))
    assert list(fields) == ["enriched_at"]


@pytest.mark.asyncio
async def test_enrich_titles_field_order(env):
    details = {"network": "HBO", "overview": "o", "poster": "12/abcdef", "runtime": 50, "status": "ended",
               "total_episodes": 3, "genres": ["A"], "ids": {"imdb": "tt9"},
               "ratings": {"imdb": {"rating": 8, "votes": 1}, "simkl": {"rating": 7}}}
    fields = await _enrich(env, {}, details)
    assert list(fields) == ["enriched_at", "network", "overview", "poster", "runtime_minutes", "is_ended",
                            "total_episodes", "genres_json", "ids", "imdb_rating",
                            "imdb_votes", "imdb_rating_source", "simkl_rating", "simkl_votes"]


@pytest.mark.asyncio
async def test_enrich_titles_matches_service_by_network(env):
    repo, client, sync = env
    sid = await repo.upsert_show(Show(title="T", ids={"simkl": 4243}))
    client.get_details = lambda media, simkl_id: _async({"network": "Apple TV+"})
    await sync.enrich_titles([sid])
    show = await repo.get_show_by_id(sid)
    assert show.network == "Apple TV+" and show.service_id == "apple_tv"


async def _async(value):
    return value


def merge_details(show, details):
    """The columns SIMKL details should change on `show`."""
    return merge_title(show, details_title(details, show.media_type))


@pytest.mark.parametrize("name", list(CASES))
def test_merge_details_matches_enrichment(name):
    kwargs, details, expected = CASES[name]
    show = Show(title="T", **{**kwargs, "ids": {"simkl": 4242, **kwargs.get("ids", {})}})
    before = show.model_dump()
    assert merge_details(show, details) == expected
    assert show.model_dump() == before  # pure: the show is not mutated


def test_merge_details_none_is_empty():
    assert merge_details(Show(title="T"), None) == {}
