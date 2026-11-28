"""Neutral titles (drivers.base) turned into what the library stores: a library entry into a Show, a title's built-in
ratings into their columns, a sequel and a title's names as stored. Pure functions: no I/O. The merge of catalogue
details into a stored title (it also needs the aired rule) is sync.titles.merge_title."""

from typing import Any, Dict, List, Optional, Tuple

from penguwatch.drivers.base import LibraryEntry, RelatedTitle, Title
from penguwatch.models import MediaType, Priority, Show, ShowStatus
from penguwatch.ratings import STORED_BUILTIN_IDS, RatingValue, builtin_rating_columns
from penguwatch.textsearch import clean_alt_titles, clean_en_title


IMDB_COLUMN = "imdb_rating"  # the column of the IMDb built-in source ...
IMDB_SOURCE_COLUMN = "imdb_rating_source"  # ... and the one that says whose score it really holds


def stored_ratings(title: Title) -> Dict[str, RatingValue]:
    """The readings for built-in sources that have no column (stored in title_ratings), with the link to the title's
    page at the service when the catalogue gives one (Title.extra["url"])."""
    url = title.extra.get("url")
    return {source: RatingValue(value=reading.value, votes=reading.votes, url=url if isinstance(url, str) else None)
            for source, reading in title.ratings.items()
            if source in STORED_BUILTIN_IDS and not reading.fallback and reading.value}


def entry_to_show(entry: LibraryEntry, current: Optional[Show] = None) -> Show:
    """The Show a library entry describes (household fields at their defaults: a new title is the first member's).
    `current` is the title as stored, when it is: its built-in rating columns are then the ones the entry's readings
    change on it (ratings_columns), so a stand-in never replaces a real IMDb value."""
    t = entry.title
    return Show(
        ids=t.ids,
        media_type=MediaType(t.media_type),
        title=t.title,
        en_title=clean_en_title(t.title, t.en_title),
        alt_titles=clean_alt_titles(t.alt_titles),
        year=t.year,
        released_on=t.released_on,
        poster=t.poster,
        banner=t.banner,
        overview=t.overview,
        genres=list(t.genres),
        network=t.network,
        status=ShowStatus(entry.status),
        priority=Priority.MEDIUM,
        **ratings_columns(t, current),
        user_rating=entry.user_rating,
        last_watched_at=entry.last_watched_at,
        total_episodes=entry.total_episodes,
        aired_episodes=entry.aired_episodes,
        watched_episodes=entry.watched_count,
        runtime_minutes=entry.runtime,
        last_watched=entry.last_watched,
        next_to_watch=entry.next_to_watch,
        is_ended=entry.is_ended,
    )


def sequel_record(related: RelatedTitle) -> Dict[str, Any]:
    """How a sequel is stored (shows.sequels_json) and shown: {ids, title, year, poster, anime_type}."""
    return {"ids": dict(related.ids), "title": related.title, "year": related.year, "poster": related.poster,
            "anime_type": related.kind}


def _unlabelled_stand_in(show: Show) -> bool:
    """An anime's IMDb value that no source name was ever recorded for and that has no votes: a real IMDb score always
    came with its votes, so this is a stand-in (MyAnimeList's, or the catalogue's own score) stored before 0021 or by a path that did not
    label it."""
    return (show.media_type == MediaType.ANIME and show.imdb_rating is not None
            and show.imdb_rating_source is None and show.imdb_votes is None)


def ratings_columns(title: Title, current: Optional[Show] = None) -> Dict[str, Any]:
    """The built-in rating columns `title`'s readings change on `current`, the title as stored (None: a new title,
    nothing stored). Every path that stores built-in ratings takes them from here: adding a title, a library entry,
    enrichment.

    A reading without a value changes nothing. A fallback reading (a stand-in: an anime's MyAnimeList score in the IMDb
    source) only fills a column that holds nothing. An anime's stand-in in the IMDb column (named, or an unlabelled one
    without votes) follows the newest stand-in the readings give: MAL's score, else the catalogue's own; a value with no
    source and none to give is cleared. A real IMDb value (named "imdb", or with votes) is never relabelled, replaced by
    a stand-in or cleared."""
    columns = builtin_rating_columns()
    fields: Dict[str, Any] = {}
    for source, reading in title.ratings.items():
        if reading.fallback or source not in columns or not reading.value:
            continue
        column, votes_column = columns[source]
        fields[column] = reading.value
        if votes_column:
            fields[votes_column] = reading.votes
        if column == IMDB_COLUMN:
            fields[IMDB_SOURCE_COLUMN] = reading.source or "imdb"
    if current is None:
        current_source, unlabelled = None, False
    else:
        current_source, unlabelled = current.imdb_rating_source, _unlabelled_stand_in(current)
    for source, reading in title.ratings.items():
        if not reading.fallback or source not in columns or not reading.value:
            continue
        column, _ = columns[source]
        if column in fields:
            continue
        held = getattr(current, column, None) if current is not None else None
        standing_in = column == IMDB_COLUMN and (current_source not in (None, "imdb") or unlabelled)
        if not held or standing_in:  # nothing yet, or an earlier stand-in: the newest one
            fields[column] = reading.value
            if column == IMDB_COLUMN:
                fields[IMDB_SOURCE_COLUMN] = reading.source
    if (IMDB_COLUMN not in fields and current is not None and current.media_type == MediaType.ANIME
            and current.imdb_rating is not None):
        # the catalogue's own score: the built-in source stored in simkl_rating, the one that stands in after MAL
        own = next((src for src, (col, _) in columns.items() if col == "simkl_rating"), None)
        reading = title.ratings.get(own) if own else None
        own_value = reading.value if reading is not None and not reading.fallback else None
        if own_value and (unlabelled or (own and current_source == own)):
            fields[IMDB_COLUMN] = own_value
            fields[IMDB_SOURCE_COLUMN] = own
        elif unlabelled and not own_value:  # nobody gives a score now, and this one has no known source
            fields[IMDB_COLUMN] = None
            fields[IMDB_SOURCE_COLUMN] = None
    return fields


def title_names(show: Show, title: Optional[Title]) -> Optional[Tuple[Optional[str], List[str]]]:
    """(English title, alternative titles) from a catalogue's details; None when there are none, so the title stays
    "not checked". The English title is None when it only restates the title."""
    if title is None:
        return None
    return clean_en_title(show.title, title.en_title), clean_alt_titles(title.alt_titles)
