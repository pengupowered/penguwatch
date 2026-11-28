"""Which shows columns a title's built-in ratings (Title.ratings) fill, on every path that stores them.

Three paths store them: adding a title (library.merge_details), a library entry (neutral.titles.entry_to_show, also
Discover's cards) and enrichment of a stored title (sync.titles.merge_title). All three take the columns from one
function, neutral.titles.ratings_columns. The tables run the same readings through each path; `expected` is
enrichment's rule (the newer one, fixed for the anime stand-ins in 0021 and 0024).

ADD_BEFORE and ENTRY_BEFORE record what the add and entry paths gave before they shared the function, where it was
something else (the characterisation, 2026-11-27): each still differs from `expected`, so the record stays honest.

The columns, in order: imdb_rating, imdb_votes, imdb_rating_source, simkl_rating, simkl_votes.
"""

import pytest

from penguwatch import library
from penguwatch.api.discover import catalog_entry
from penguwatch.drivers.base import LibraryEntry, RatingReading as R, SyncChange, Title
from penguwatch.drivers.simkl.mapper import details_title, parse_entry
from penguwatch.models import MediaType, Show, ShowCreateRequest
from penguwatch.neutral.titles import entry_to_show, ratings_columns
from penguwatch.sync.titles import merge_title

COLS = ("imdb_rating", "imdb_votes", "imdb_rating_source", "simkl_rating", "simkl_votes")
ANIME, SHOW, MOVIE = MediaType.ANIME, MediaType.SHOW, MediaType.MOVIE
NONE = (None, None, None, None, None)

IMDB = {"imdb": R(8.2, 5000, source="imdb")}
SIMKL = {"simkl": R(7.5, 30)}
MAL = {"imdb": R(8.1, fallback=True, source="mal")}  # the IMDb source holds MAL's score for an anime (a stand-in)

# A new title (nothing stored, nothing typed): name -> (media type, readings, expected columns)
NEW = {
    "nothing": (SHOW, {}, NONE),
    "real_imdb_with_votes": (ANIME, IMDB, (8.2, 5000, "imdb", None, None)),
    "real_imdb_without_votes": (SHOW, {"imdb": R(8.2, source="imdb")}, (8.2, None, "imdb", None, None)),
    "real_imdb_and_simkl": (ANIME, {**IMDB, **SIMKL}, (8.2, 5000, "imdb", 7.5, 30)),
    "imdb_reading_without_a_source_is_imdb": (SHOW, {"imdb": R(8.2, 10)}, (8.2, 10, "imdb", None, None)),
    "simkl_only_show": (SHOW, SIMKL, (None, None, None, 7.5, 30)),
    "mal_stand_in_for_an_anime": (ANIME, MAL, (8.1, None, "mal", None, None)),
    "mal_and_simkl_for_an_anime": (ANIME, {**MAL, **SIMKL}, (8.1, None, "mal", 7.5, 30)),
    # the catalogue's own score stands in only where it already does (enrichment follows it, never starts it)
    "simkl_only_anime": (ANIME, SIMKL, (None, None, None, 7.5, 30)),
    # a stand-in fills an empty column whatever the media type (only the catalogue decides to give one)
    "mal_stand_in_for_a_show": (SHOW, MAL, (8.1, None, "mal", None, None)),
    "mal_and_simkl_for_a_movie": (MOVIE, {**MAL, **SIMKL}, (8.1, None, "mal", 7.5, 30)),
    # a stand-in without a name stays unnamed: never called "imdb"
    "stand_in_without_a_source": (ANIME, {"imdb": R(8.1, fallback=True)}, (8.1, None, None, None, None)),
    # a stand-in's votes are not IMDb votes (votes mark a real IMDb score)
    "stand_in_with_votes": (ANIME, {"imdb": R(8.1, 40, fallback=True, source="mal")}, (8.1, None, "mal", None, None)),
    # a reading that names its stand-in without being a fallback (a SIMKL library entry's, before 2026-11-27): stored
    # under that name
    "entry_mal_named": (ANIME, {"imdb": R(8.1, source="mal"), **SIMKL}, (8.1, None, "mal", 7.5, 30)),
    "entry_simkl_named": (ANIME, {"imdb": R(7.5, source="simkl"), **SIMKL}, (7.5, None, "simkl", 7.5, 30)),
    # no value: nothing stored, not even the votes
    "imdb_votes_without_a_value": (SHOW, {"imdb": R(None, 7, source="imdb")}, NONE),
    "simkl_votes_without_a_value": (ANIME, {"simkl": R(None, 3)}, NONE),
    "zero_is_no_value": (MOVIE, {"imdb": R(0, 0, source="imdb")}, NONE),
    "column_less_source_ignored": (SHOW, {"tvmaze": R(8.4)}, NONE),
}

# A title added with an IMDb value typed in (the Add title dialog): name -> (media type, readings, typed, expected).
# The typed value is what is stored before the catalogue's readings; enrichment treats it like any stored value
# without a source or votes (an anime's is a stand-in: the newest one replaces it, or it is cleared).
TYPED = {
    "real_imdb_replaces_typed": (SHOW, IMDB, 6.0, (8.2, 5000, "imdb", None, None)),
    "typed_kept_for_a_show": (SHOW, SIMKL, 6.0, (6.0, None, None, 7.5, 30)),
    "typed_kept_against_a_stand_in_for_a_show": (SHOW, MAL, 6.0, (6.0, None, None, None, None)),
    "typed_kept_without_readings_for_a_movie": (MOVIE, {}, 6.0, (6.0, None, None, None, None)),
    "mal_replaces_typed_for_an_anime": (ANIME, MAL, 6.0, (8.1, None, "mal", None, None)),
    "simkl_replaces_typed_for_an_anime": (ANIME, SIMKL, 6.0, (7.5, None, "simkl", 7.5, 30)),
    "typed_cleared_for_an_anime_without_scores": (ANIME, {"tvmaze": R(8.4)}, 6.0, NONE),
    "real_imdb_replaces_typed_for_an_anime": (ANIME, {**IMDB, **SIMKL}, 6.0, (8.2, 5000, "imdb", 7.5, 30)),
}

# A stored title enriched again: name -> (stored columns, media type, readings, expected columns afterwards)
STORED = {
    # a real IMDb value (votes, or named "imdb") is never relabelled, replaced by a stand-in or cleared
    "voted_value_kept_against_mal": ((8.1, 50, None, None, None), ANIME, MAL, (8.1, 50, None, None, None)),
    "voted_value_kept_against_simkl": ((7.0, 40, None, None, None), ANIME, SIMKL, (7.0, 40, None, 7.5, 30)),
    "voted_value_kept_without_scores": ((7.0, 40, None, None, None), ANIME, {}, (7.0, 40, None, None, None)),
    "named_imdb_kept_against_mal": ((6.5, None, "imdb", None, None), ANIME, MAL, (6.5, None, "imdb", None, None)),
    "named_imdb_kept_without_scores": ((6.5, None, "imdb", None, None), ANIME, {}, (6.5, None, "imdb", None, None)),
    "real_imdb_updates_a_real_one": ((6.5, 10, "imdb", None, None), ANIME, IMDB, (8.2, 5000, "imdb", None, None)),
    "real_imdb_replaces_a_stand_in": ((8.1, None, "mal", None, None), ANIME, IMDB, (8.2, 5000, "imdb", None, None)),
    # stand-ins follow the newest one: MAL's, else the catalogue's own
    "mal_follows_mal": ((7.0, None, "mal", None, None), ANIME, MAL, (8.1, None, "mal", None, None)),
    "mal_replaces_a_simkl_stand_in": ((7.0, None, "simkl", 7.0, 3), ANIME, MAL, (8.1, None, "mal", 7.0, 3)),
    "simkl_stand_in_follows_simkl": ((7.0, None, "simkl", 7.0, 3), ANIME, SIMKL, (7.5, None, "simkl", 7.5, 30)),
    "mal_stand_in_kept_when_only_simkl": ((7.0, None, "mal", None, None), ANIME, SIMKL, (7.0, None, "mal", 7.5, 30)),
    "named_stand_in_kept_without_scores": ((7.0, None, "mal", None, None), ANIME, {}, (7.0, None, "mal", None, None)),
    # an unlabelled anime value without votes (stored before 0021) is a stand-in
    "unlabelled_named_by_mal": ((8.1, None, None, None, None), ANIME, MAL, (8.1, None, "mal", None, None)),
    "unlabelled_replaced_by_simkl": ((10.0, None, None, None, None), ANIME, SIMKL, (7.5, None, "simkl", 7.5, 30)),
    "unlabelled_cleared_without_scores": ((10.0, None, None, None, None), ANIME, {}, NONE),
    "unlabelled_of_a_show_kept": ((7.0, None, None, None, None), SHOW, SIMKL, (7.0, None, None, 7.5, 30)),
    "show_with_a_value_ignores_a_stand_in": ((6.5, 10, None, None, None), SHOW, MAL, (6.5, 10, None, None, None)),
}

# Where a path gave something else before the one function (ratings_columns): (table, name) -> columns.
# The add path: the catalogue's own score stood in for an anime without IMDb or MAL; a stand-in only for anime; a
# reading's own name ignored ("imdb" for anything not a fallback); votes stored without a value; a typed value kept
# where enrichment replaces or clears it (and once labelled "mal" while still holding the typed number).
ADD_BEFORE = {
    ("NEW", "simkl_only_anime"): (7.5, None, "simkl", 7.5, 30),
    ("NEW", "mal_stand_in_for_a_show"): NONE,
    ("NEW", "mal_and_simkl_for_a_movie"): (None, None, None, 7.5, 30),
    ("NEW", "stand_in_without_a_source"): (8.1, None, "imdb", None, None),
    ("NEW", "entry_mal_named"): (8.1, None, "imdb", 7.5, 30),
    ("NEW", "entry_simkl_named"): (7.5, None, "imdb", 7.5, 30),
    ("NEW", "imdb_votes_without_a_value"): (None, 7, None, None, None),
    ("NEW", "simkl_votes_without_a_value"): (None, None, None, None, 3),
    ("NEW", "zero_is_no_value"): (None, 0, None, None, None),
    ("TYPED", "mal_replaces_typed_for_an_anime"): (6.0, None, "mal", None, None),
    ("TYPED", "simkl_replaces_typed_for_an_anime"): (6.0, None, None, 7.5, 30),
    ("TYPED", "typed_cleared_for_an_anime_without_scores"): (6.0, None, None, None, None),
}
# The library entry path (and Discover's cards): a stand-in without a name called "imdb", a stand-in's votes stored,
# a reading without a value stored as None (with its votes), a zero stored.
ENTRY_BEFORE = {
    "stand_in_without_a_source": (8.1, None, "imdb", None, None),
    "stand_in_with_votes": (8.1, 40, "mal", None, None),
    "imdb_votes_without_a_value": (None, 7, None, None, None),
    "simkl_votes_without_a_value": (None, None, None, None, 3),
    "zero_is_no_value": (0, 0, None, None, None),
}


def _title(media, readings):
    return Title(media_type=media.value, title="T", ratings=dict(readings))


def _row(obj):
    return tuple(getattr(obj, c) for c in COLS)


def _stored(media, row):
    return Show(title="T", media_type=media, **dict(zip(COLS, row)))


def add_path(media, readings, typed=None):
    merged = library.merge_details(ShowCreateRequest(title="T", imdb_rating=typed), _title(media, readings), media)
    return _row(merged)


def enrich_path(media, readings, stored=NONE):
    show = _stored(media, stored)
    fields = merge_title(show, _title(media, readings))
    return tuple(fields.get(c, getattr(show, c)) for c in COLS)


def entry_path(media, readings):
    return _row(entry_to_show(LibraryEntry(title=_title(media, readings), status="plantowatch", runtime=24)))


@pytest.mark.parametrize("name", list(NEW))
def test_a_new_title(name):
    media, readings, expected = NEW[name]
    assert enrich_path(media, readings) == expected
    assert add_path(media, readings) == expected
    assert entry_path(media, readings) == expected
    columns = ratings_columns(_title(media, readings))
    assert tuple(columns.get(c) for c in COLS) == expected
    card = catalog_entry(_title(media, readings))  # Discover: the same values (the vote counts left out)
    assert {c: card[c] for c in COLS if c in card} == {c: v for c, v in columns.items() if not c.endswith("_votes")}


@pytest.mark.parametrize("name", list(TYPED))
def test_a_title_added_with_a_typed_value(name):
    """The typed value is stored as enrichment would leave it, so the next enrichment changes nothing."""
    media, readings, typed, expected = TYPED[name]
    assert enrich_path(media, readings, (typed, None, None, None, None)) == expected
    assert add_path(media, readings, typed) == expected
    assert enrich_path(media, readings, add_path(media, readings, typed)) == expected


@pytest.mark.parametrize("name", list(STORED))
def test_a_stored_title_enriched_again(name):
    stored, media, readings, expected = STORED[name]
    assert enrich_path(media, readings, stored) == expected
    show = _stored(media, stored)
    columns = ratings_columns(_title(media, readings), show)
    assert tuple(columns.get(c, getattr(show, c)) for c in COLS) == expected


@pytest.mark.parametrize("name", list(NEW))
def test_a_new_title_is_what_its_first_enrichment_leaves(name):
    """No drift: enriching a just-added title with the same readings changes no rating column."""
    media, readings, expected = NEW[name]
    assert enrich_path(media, readings, add_path(media, readings)) == expected


def test_the_records_of_the_old_paths_are_real_differences():
    for (table, name), before in ADD_BEFORE.items():
        expected = NEW[name][2] if table == "NEW" else TYPED[name][3]
        assert before != expected, (table, name)
    for name, before in ENTRY_BEFORE.items():
        assert before != NEW[name][2], name


def test_a_real_imdb_value_is_never_relabelled_or_lost():
    """Data-critical: a stored IMDb value with votes or named "imdb" survives every reading that is not a real IMDb
    one, on an anime too."""
    stand_ins = [{}, MAL, SIMKL, {**MAL, **SIMKL}, {"imdb": R(8.1, fallback=True)}, {"tvmaze": R(8.4)}]
    for stored in [(7.0, 40, None, None, None), (7.0, None, "imdb", None, None), (7.0, 40, "imdb", None, None)]:
        for media in (ANIME, SHOW, MOVIE):
            for readings in stand_ins:
                after = enrich_path(media, readings, stored)
                assert after[:3] == stored[:3], (stored, media, readings, after)


def test_the_simkl_driver_readings_take_the_same_way():
    """The real shapes: SIMKL details and a library entry (both give MAL's or SIMKL's score as a named fallback)."""
    details = details_title({"title": "A", "ratings": {"mal": {"rating": 8.1}, "simkl": {"rating": 7.5, "votes": 30}}},
                            ANIME)
    assert add_path(ANIME, details.ratings) == enrich_path(ANIME, details.ratings) == (8.1, None, "mal", 7.5, 30)
    entry = parse_entry({"anime": {"title": "A", "ids": {"simkl": 1}, "ratings": {"simkl": {"rating": 7.5, "votes": 30}}},
                         "status": "watching"}, is_anime=True)
    assert entry_path(ANIME, entry.title.ratings) == enrich_path(ANIME, entry.title.ratings) == (
        7.5, None, "simkl", 7.5, 30)

    assert entry.title.ratings["imdb"].fallback and entry.title.ratings["imdb"].source == "simkl"


# --- a library entry pulled for a stored title: its readings change the columns as enrichment's do (merge review F5) ---

@pytest.fixture
async def env(make_sync_env):
    return await make_sync_env("entry-ratings.db", review_mode="off")


async def pull_entry(sync, item, is_anime=True):
    """Applies a SIMKL library entry (/sync/all-items shape) the way a pull does."""
    entry = parse_entry(item, is_anime=is_anime)
    await sync._apply_change(SyncChange(kind="entry", media_type=entry.title.media_type, ids=entry.title.ids,
                                        entry=entry), set())


def anime_item(simkl_id, ratings):
    return {"status": "watching", "show": {"title": "Frieren", "ids": {"simkl": simkl_id}, "ratings": ratings}}


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [(8.9, 20000, "imdb"), (8.9, None, "imdb"), (8.9, 20000, None)])
@pytest.mark.parametrize("ratings", [{"mal": {"rating": 9.3}, "simkl": {"rating": 9.0}}, {"simkl": {"rating": 9.0}}])
async def test_a_library_entry_with_only_mal_or_simkl_keeps_a_real_imdb_value(env, stored, ratings):
    """Data-critical: an anime's stored IMDb value that is real (named "imdb", or with votes) is not replaced or
    relabelled by the stand-in a library entry carries when SIMKL has no IMDb score for it."""
    repo, _, sync = env
    sid = await repo.upsert_show(Show(ids={"simkl": 555}, title="Frieren", media_type=ANIME,
                                      **dict(zip(COLS[:3], stored))))
    await pull_entry(sync, anime_item(555, ratings))
    show = await repo.get_show_by_id(sid)
    assert _row(show)[:3] == stored and show.simkl_rating == 9.0


@pytest.mark.asyncio
@pytest.mark.parametrize("ratings, expected", [
    ({"mal": {"rating": 9.3}, "simkl": {"rating": 9.0, "votes": 12}}, (9.3, None, "mal", 9.0, 12)),
    ({"simkl": {"rating": 9.0, "votes": 12}}, (9.0, None, "simkl", 9.0, 12)),
])
async def test_a_library_entry_stand_in_still_fills_an_empty_imdb_column_of_an_anime_labelled(env, ratings, expected):
    repo, _, sync = env
    sid = await repo.upsert_show(Show(ids={"simkl": 556}, title="Frieren", media_type=ANIME))
    await pull_entry(sync, anime_item(556, ratings))
    assert _row(await repo.get_show_by_id(sid)) == expected


@pytest.mark.asyncio
async def test_a_library_entry_changes_a_stored_title_as_enrichment_does_but_clears_nothing(env):
    """Every STORED case through the pull's apply path: the columns enrichment leaves, except that a pull only writes
    values (a column enrichment would clear keeps its value: unlabelled_cleared_without_scores)."""
    repo, _, sync = env
    for k, (name, (stored, media, readings, expected)) in enumerate(STORED.items(), start=1000):
        sid = await repo.upsert_show(Show(ids={"simkl": k}, title=name, media_type=media, **dict(zip(COLS, stored))))
        entry = LibraryEntry(title=Title(media_type=media.value, title=name, ids={"simkl": k}, ratings=dict(readings)),
                             status="plantowatch", runtime=24)
        await sync._apply_change(SyncChange(kind="entry", media_type=media.value, ids={"simkl": k}, entry=entry), set())
        want = tuple(e if e is not None else st for e, st in zip(expected, stored))
        assert _row(await repo.get_show_by_id(sid)) == want, name
