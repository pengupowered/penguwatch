"""Rules for turning a create request plus a catalogue's details (drivers.base.Title) into a Show.

Everything here is pure (no I/O, no global state), so each rule can be tested on its own.
sync/add_title.py does the lookups and persistence and calls these in order:

    search_media_types -> pick_search_match  (find the catalogue's title from a name)
    merge_details                            (request fields + catalogue details -> one set of fields)
    assemble_show                            (media-type rules, defaults, final Show)
"""

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from penguwatch import clock
from penguwatch.drivers.base import Title
from penguwatch.models import MediaType, Show, ShowCreateRequest, ShowStatus
from penguwatch.neutral.titles import ratings_columns
from penguwatch.release import has_aired
from penguwatch.textsearch import clean_alt_titles, clean_en_title

DEFAULT_RUNTIME = {MediaType.MOVIE: 110, MediaType.ANIME: 24, MediaType.SHOW: 45}


def search_media_types(media_type: Optional[MediaType]) -> Tuple[str, ...]:
    """What to search for a requested type: a series may be filed as anime."""
    return {"movie": ("movie",), "anime": ("anime",), "show": ("show", "anime")}.get(
        media_type.value if media_type else "", ("show", "anime", "movie")
    )


_REFS = (
    (re.compile(r"themoviedb\.org/(tv|movie)/(\d{1,12})(?!\d)", re.I | re.A), "tmdb"),
    (re.compile(r"imdb\.com/title/(tt\d{6,12})(?!\d)", re.I | re.A), "imdb"),
    (re.compile(r"\A(tt\d{6,12})\Z", re.I | re.A), "imdb"),
)
_REF_MEDIA = {"tv": "show", "movie": "movie"}


def parse_title_ref(text: str) -> Optional[Tuple[str, Any, Optional[str]]]:
    """(provider, id, media type or None) when `text` is a pasted TMDB or IMDb link, or a bare IMDb id
    ("tt0072562"); None for anything else (a title to search for). A bare number is never taken for an id. A catalogue's own links are
    its business (`parse_link` on the catalogue)."""
    text = text.strip()
    for pattern, provider in _REFS:
        m = pattern.search(text)
        if not m:
            continue
        if provider == "imdb":
            return provider, m.group(1).lower(), None
        return provider, int(m.group(2)), _REF_MEDIA[m.group(1).lower()]
    return None


def _year(match: Any) -> Optional[int]:
    year = match.get("year") if isinstance(match, dict) else getattr(match, "year", None)
    return int(year) if year else None


def pick_search_match(matches: Sequence[Any], year: Optional[int]) -> Optional[Any]:
    """First result, preferring ones within a year of the requested year."""
    if year:
        near = [m for m in matches if not _year(m) or abs(_year(m) - year) <= 1]
        matches = near or list(matches)
    return matches[0] if matches else None


def parse_genres(raw: Any) -> List[str]:
    if isinstance(raw, str):
        return [g.strip() for g in raw.split(",") if g.strip()]
    return list(raw or [])


def parse_runtime(raw: Any) -> Optional[int]:
    try:
        return int(raw) if raw else None
    except (TypeError, ValueError):
        return None


def parse_tmdb_id(ids: Dict[str, Any], current: Optional[int]) -> Optional[int]:
    if current:
        return current
    try:
        return int(ids["tmdb"]) if ids.get("tmdb") else None
    except (TypeError, ValueError):
        return current


# The built-in rating columns Merged carries (neutral.titles.ratings_columns fills them)
RATING_COLUMNS = ("imdb_rating", "imdb_votes", "imdb_rating_source", "simkl_rating", "simkl_votes")


@dataclass
class Merged:
    """Request fields overlaid with whatever the catalogue knew."""

    title: str
    en_title: Optional[str] = None
    alt_titles: List[str] = field(default_factory=list)
    year: Optional[int] = None
    overview: Optional[str] = None
    network: Optional[str] = None
    poster: Optional[str] = None
    banner: Optional[str] = None
    genres: List[str] = field(default_factory=list)
    imdb_rating: Optional[float] = None
    simkl_rating: Optional[float] = None
    imdb_votes: Optional[int] = None
    imdb_rating_source: Optional[str] = None
    simkl_votes: Optional[int] = None
    released_on: Optional[str] = None
    total_episodes: int = 0
    aired_episodes: int = 0
    ids: Dict[str, Any] = field(default_factory=dict)
    runtime: Optional[int] = None
    is_ended: bool = False
    enriched: bool = False


def merge_details(payload: ShowCreateRequest, details: Optional[Title], media_type: MediaType) -> Merged:
    m = Merged(
        title=payload.title, year=payload.year, overview=payload.overview, network=payload.network,
        poster=payload.poster, banner=payload.banner, genres=list(payload.genres or []),
        imdb_rating=payload.imdb_rating, total_episodes=payload.total_episodes,
        aired_episodes=payload.aired_episodes, ids=dict(payload.ids),
    )
    if not details:
        return m
    m.enriched = True
    m.title = details.title or m.title
    m.en_title = clean_en_title(m.title, details.en_title)
    m.alt_titles = clean_alt_titles(details.alt_titles)
    m.year = details.year or m.year
    m.overview = details.overview or m.overview
    m.network = details.network or m.network
    m.poster = details.poster or m.poster
    m.banner = details.banner or m.banner
    m.genres = list(dict.fromkeys(m.genres + [g for g in details.genres if g]))
    m.released_on = details.released_on
    if details.total_episodes:
        # details give a total, not what has aired: every episode counts only for a title that is out
        m.total_episodes = details.total_episodes
        m.aired_episodes = details.total_episodes if has_aired(m.released_on, None, m.year, clock.today()) else 0
    m.runtime = parse_runtime(details.runtime)
    m.is_ended = str(details.status or "").lower() == "ended"
    ids = details.ids
    if not m.ids.get("imdb") and ids.get("imdb"):
        m.ids["imdb"] = ids["imdb"]
    tmdb = parse_tmdb_id(ids, m.ids.get("tmdb"))
    if tmdb:
        m.ids["tmdb"] = tmdb
    # the built-in ratings as enrichment would store them over the request's (a typed IMDb value: no source, no votes)
    typed = Show(title=m.title, media_type=media_type, imdb_rating=m.imdb_rating)
    ratings = ratings_columns(details, typed)
    for column in RATING_COLUMNS:
        setattr(m, column, ratings.get(column, getattr(typed, column)))
    return m


def normalize_status(media_type: MediaType, status: ShowStatus, watched: int) -> Tuple[ShowStatus, int]:
    """Movies are never 'watching' or 'on hold', and their progress is 0 or 1."""
    if media_type == MediaType.MOVIE:
        if status in (ShowStatus.WATCHING, ShowStatus.HOLD):
            status = ShowStatus.PLANTOWATCH
        watched = 1 if status == ShowStatus.COMPLETED else 0
    return status, watched


def assemble_show(
    payload: ShowCreateRequest,
    merged: Merged,
    *,
    ids: Dict[str, Any],
    media_type: MediaType,
    service_id: Optional[str],
    network: Optional[str],
) -> Show:
    genres = list(merged.genres)
    total, aired, ended = merged.total_episodes, merged.aired_episodes, merged.is_ended
    if media_type == MediaType.ANIME and "Anime" not in genres:
        genres.append("Anime")
    if media_type == MediaType.MOVIE:
        # a movie has aired once it is out; one typed in by hand (no catalogue details) is taken as out unless its
        # year is still to come
        out = has_aired(merged.released_on, None, merged.year, clock.today()) or (
            not merged.enriched and not (merged.year and merged.year > clock.today().year))
        total, aired = 1, 1 if out else 0
        ended = True
    status, watched = normalize_status(media_type, payload.status, payload.watched_episodes)
    return Show(
        title=merged.title, en_title=merged.en_title, alt_titles=merged.alt_titles, year=merged.year, ids={**ids, **{k: v for k, v in merged.ids.items() if k not in ids}},
        media_type=media_type, network=network, service_id=service_id, service_manual=bool(payload.service_id),
        status=status, priority=payload.priority, household=list(payload.household),
        overview=merged.overview, poster=merged.poster, banner=merged.banner, genres=genres,
        imdb_rating=merged.imdb_rating, imdb_votes=merged.imdb_votes, simkl_rating=merged.simkl_rating,
        imdb_rating_source=merged.imdb_rating_source, simkl_votes=merged.simkl_votes, released_on=merged.released_on,
        total_episodes=total, aired_episodes=aired, watched_episodes=watched,
        runtime_minutes=merged.runtime or DEFAULT_RUNTIME[media_type],
        is_ended=ended,
        enriched_at=clock.utc_now().isoformat() if merged.enriched else None,
    )
