"""SIMKL answers turned into the neutral types of drivers.base: no I/O, no repository access.

Everything here is a plain function over SIMKL JSON (or constants), so it can be tested without a client, a
database or an event loop.
"""

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from penguwatch import clock
from penguwatch.drivers.base import (
    Episode, LibraryEntry, RatingReading, RelatedTitle, ScheduledEpisode, Title, normal_ids,
)
from penguwatch.drivers.simkl.client import extract_simkl_id, fanart_url, poster_url
from penguwatch.models import MediaType, Show, ShowStatus
from penguwatch.neutral.episodes import format_episode_code
from penguwatch.neutral.titles import entry_to_show, title_names as _title_names
from penguwatch.release import has_aired, iso_date, local_day, utc_instant

# /sync/all-items/{type} name -> (activities block name, local media type)
SYNC_TYPE_INFO = {
    "shows": ("tv_shows", MediaType.SHOW),
    "anime": ("anime", MediaType.ANIME),
    "movies": ("movies", MediaType.MOVIE),
}
MEDIA_OF = {mt.value: media for media, (_, mt) in SYNC_TYPE_INFO.items()}  # "show" -> "shows"
DETAIL_MEDIA = {"show": "tv", "anime": "anime", "movie": "movies"}  # SIMKL's catalogue path segment
STATUS_BUCKETS = ("watching", "plantowatch", "hold", "completed", "dropped")
STATUS_MAP = {s.value: s for s in ShowStatus}
READ_ONLY_MSG = ("Your SIMKL login is read-only, so changes can't be sent. Click 'Connect SIMKL with Device PIN' "
                 "and approve again to grant write access; queued changes will then go through.")
DEFAULT_RUNTIME = {MediaType.MOVIE: 110, MediaType.ANIME: 24, MediaType.SHOW: 45}
# The external ids a SIMKL record carries that PenguWatch keeps (SIMKL's own first)
KEPT_IDS = ("imdb", "tmdb", "tvdb")


def _int(v):
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


_US_DATE = re.compile(r"(\d{2})/(\d{2})/(\d{4})", re.ASCII)


def released_on(obj: Dict[str, Any]) -> Optional[str]:
    """When a title first came out, as YYYY-MM-DD: a movie's `released`, a series' `first_aired` (a date-time); the
    trending files' `release_date` is MM/DD/YYYY. None when SIMKL does not say (an unannounced title)."""
    for key in ("released", "first_aired"):
        day = local_day(obj.get(key), clock.tz())
        if day:
            return day
    m = _US_DATE.fullmatch(str(obj.get("release_date") or ""))
    return iso_date(f"{m.group(3)}-{m.group(1)}-{m.group(2)}") if m else None


def item_obj(item: Dict[str, Any]) -> Dict[str, Any]:
    return item.get("show") or item.get("movie") or item.get("anime") or item


def title_ids(obj: Dict[str, Any]) -> Dict[str, Any]:
    """{"simkl": ..., "imdb": ..., "tmdb": ..., "tvdb": ...} from a SIMKL record (those it has)."""
    ids = obj.get("ids") or {}
    return normal_ids({"simkl": extract_simkl_id(obj), "imdb": ids.get("imdb"), "tmdb": _int(ids.get("tmdb")),
                       "tvdb": _int(ids.get("tvdb"))})


def raw_ids(obj: Dict[str, Any]) -> Dict[str, Any]:
    """Like title_ids, with TMDB and TVDB ids as SIMKL wrote them (catalogue details)."""
    ids = obj.get("ids") or {}
    return normal_ids({"simkl": extract_simkl_id(obj), **{k: ids.get(k) for k in KEPT_IDS}})


def extract_watched(item: Dict[str, Any]) -> Optional[List[Tuple[int, int, Optional[str]]]]:
    """Per-episode watched list from an extended=full item, or None if not included."""
    seasons = item.get("seasons")
    if not isinstance(seasons, list):
        return None
    out = []
    for s in seasons:
        snum = s.get("number")
        for ep in s.get("episodes") or []:
            if snum is None or ep.get("number") is None:
                continue
            out.append((int(snum), int(ep["number"]), ep.get("watched_at")))
    return out


# ---------------------------------------------------------------- library entries (/sync/all-items, /sync/ratings)


def _infer_media_type(item: Dict[str, Any], is_anime: bool, media_type: Optional[MediaType]) -> MediaType:
    if media_type is not None:
        return media_type
    if item.get("movie"):
        return MediaType.MOVIE
    if is_anime or item.get("anime"):
        return MediaType.ANIME
    return MediaType.SHOW


def _parse_genres(obj: Dict[str, Any], media_type: MediaType) -> List[str]:
    genres = obj.get("genres") or []
    if isinstance(genres, str):
        genres = [g.strip() for g in genres.split(",") if g.strip()]
    genres = list(genres)
    if media_type == MediaType.ANIME and "Anime" not in genres:
        genres.append("Anime")
    return genres


def _parse_ratings(obj: Dict[str, Any], media_type: MediaType) -> Tuple[Any, Any, Any, Any, Optional[str]]:
    """(simkl_rating, simkl_votes, imdb_rating, imdb_votes, imdb_source): anime without IMDb falls back to MAL, then
    SIMKL; `imdb_source` says which of 'imdb', 'mal' and 'simkl' the imdb_rating really is (None without one)."""
    ratings = obj.get("ratings") or {}
    simkl_rating = simkl_votes = imdb_rating = imdb_votes = None
    if isinstance(ratings, dict):
        if isinstance(ratings.get("simkl"), dict):
            simkl_rating = ratings["simkl"].get("rating")
            simkl_votes = ratings["simkl"].get("votes")
        if isinstance(ratings.get("imdb"), dict):
            imdb_rating = ratings["imdb"].get("rating")
            imdb_votes = ratings["imdb"].get("votes")
        source = "imdb"
        if media_type == MediaType.ANIME and not imdb_rating:
            if isinstance(ratings.get("mal"), dict):
                imdb_rating = ratings["mal"].get("rating")
                source = "mal"
            elif simkl_rating:
                imdb_rating = simkl_rating
                source = "simkl"
    else:
        source = "imdb"
    return simkl_rating, simkl_votes, imdb_rating, imdb_votes, (source if imdb_rating else None)


def _movie_progress(obj: Dict[str, Any], status: ShowStatus) -> Dict[str, Any]:
    # a movie has aired once it is out: its release date is today or earlier (without one: its year is before this one)
    out = has_aired(released_on(obj), None, _int(obj.get("year")), clock.today())
    return {
        "total_episodes": 1,
        "aired_episodes": 1 if out else 0,
        "watched_episodes": 1 if status == ShowStatus.COMPLETED else 0,
        "runtime_minutes": _int(obj.get("runtime")) or 110,
        "next_to_watch": None,
        "last_watched": None,
        "is_ended": True,
    }


def _aired_episodes(item: Dict[str, Any], obj: Dict[str, Any], total_episodes: int) -> int:
    if item.get("not_aired_episodes_count") is not None:
        return max(0, total_episodes - item["not_aired_episodes_count"])
    if obj.get("aired_episodes") is not None:
        return obj["aired_episodes"]
    # SIMKL gives no count: every episode has aired only when something says the title is out (an unannounced title
    # comes with a total and nothing else)
    if (item.get("watched_episodes_count") or 0) > 0 or has_aired(
            released_on(obj), None, _int(obj.get("year")), clock.today()):
        return total_episodes
    return 0


def _next_to_watch(item: Dict[str, Any]) -> Optional[str]:
    nti = item.get("next_to_watch_info") or {}
    if nti.get("season") is not None and nti.get("episode") is not None:
        return format_episode_code(nti["season"], nti["episode"])
    return item.get("next_to_watch")


def _series_progress(item: Dict[str, Any], obj: Dict[str, Any], media_type: MediaType) -> Dict[str, Any]:
    total_episodes = (
        item.get("total_episodes_count") or obj.get("total_episodes") or obj.get("episodes_count") or 0
    )
    return {
        "total_episodes": total_episodes,
        "aired_episodes": _aired_episodes(item, obj, total_episodes),
        "watched_episodes": item.get("watched_episodes_count") or 0,
        "runtime_minutes": _int(obj.get("runtime")) or (24 if media_type == MediaType.ANIME else 45),
        "last_watched": item.get("last_watched"),
        "next_to_watch": _next_to_watch(item),
        "is_ended": str(obj.get("status", "")).lower() == "ended",
    }


def parse_entry(item: Dict[str, Any], is_anime: bool = False,
                media_type: Optional[MediaType] = None) -> Optional[LibraryEntry]:
    """A library entry from /sync/all-items (or a catalogue/search record); None without a title."""
    media_type = _infer_media_type(item, is_anime, media_type)
    obj = item_obj(item)
    if not obj or not obj.get("title"):
        return None
    simkl_rating, simkl_votes, imdb_rating, imdb_votes, imdb_source = _parse_ratings(obj, media_type)
    # an anime's MAL or SIMKL score in the IMDb source is a stand-in (a fallback): it only fills an empty column or
    # follows an earlier stand-in, never replacing a real IMDb value (neutral.titles.ratings_columns)
    ratings: Dict[str, RatingReading] = {"simkl": RatingReading(simkl_rating, simkl_votes),
                                         "imdb": RatingReading(imdb_rating, imdb_votes, source=imdb_source,
                                                               fallback=imdb_source in ("mal", "simkl"))}
    status = STATUS_MAP.get(item.get("status") or "", ShowStatus.PLANTOWATCH)
    progress = _movie_progress(obj, status) if media_type == MediaType.MOVIE else _series_progress(item, obj, media_type)
    title = Title(
        media_type=media_type.value, title=obj["title"], ids=title_ids(obj), en_title=obj.get("en_title"),
        alt_titles=obj.get("alt_titles"), year=_int(obj.get("year")), released_on=released_on(obj),
        poster=poster_url(obj.get("poster")),
        banner=fanart_url(obj.get("fanart")), overview=obj.get("overview"), genres=_parse_genres(obj, media_type),
        network=obj.get("network"), ratings=ratings,
    )
    return LibraryEntry(
        title=title, status=status.value, has_rating="user_rating" in item, user_rating=item.get("user_rating"),
        watched=extract_watched(item), watched_count=progress["watched_episodes"],
        total_episodes=progress["total_episodes"], aired_episodes=progress["aired_episodes"],
        last_watched=progress["last_watched"], next_to_watch=progress["next_to_watch"],
        last_watched_at=item.get("last_watched_at"), is_ended=progress["is_ended"],
        runtime=progress["runtime_minutes"],
    )


def parse_show_item(item: Dict[str, Any], is_anime: bool = False,
                    media_type: Optional[MediaType] = None) -> Optional[Show]:
    """The Show a library entry describes (parse_entry, then the generic neutral.titles.entry_to_show)."""
    entry = parse_entry(item, is_anime=is_anime, media_type=media_type)
    return entry_to_show(entry) if entry else None


# ---------------------------------------------------------------- catalogue: details, episodes, relations


def extract_sequels(details: Dict[str, Any]) -> List[RelatedTitle]:
    """Direct sequels from an anime's SIMKL relations."""
    out = []
    for rel in details.get("relations") or []:
        if rel.get("relation_type") != "sequel" or not rel.get("is_direct"):
            continue
        if rel.get("anime_type") not in (None, "tv", "ona", "ova", "movie"):
            continue
        sid = extract_simkl_id(rel)
        if sid:
            out.append(RelatedTitle(ids={"simkl": sid}, title=rel.get("en_title") or rel.get("title"),
                                    year=_int(rel.get("year")), poster=poster_url(rel.get("poster")),
                                    kind=rel.get("anime_type")))
    return out


def _detail_genres(d: Dict[str, Any]) -> List[str]:
    g = d.get("genres") or []
    if isinstance(g, str):
        g = [x.strip() for x in g.split(",")]
    return list(g)


def details_title(details: Dict[str, Any], media_type: MediaType) -> Optional[Title]:
    """A title's SIMKL details (GET /{tv|anime|movies}/{id}); None when there are none."""
    if not details:
        return None
    ratings: Dict[str, RatingReading] = {}
    r = details.get("ratings")
    r = r if isinstance(r, dict) else {}
    if isinstance(r.get("imdb"), dict) and r["imdb"].get("rating"):
        ratings["imdb"] = RatingReading(r["imdb"]["rating"], r["imdb"].get("votes"), source="imdb")
    if isinstance(r.get("simkl"), dict) and r["simkl"].get("rating"):
        ratings["simkl"] = RatingReading(r["simkl"]["rating"], r["simkl"].get("votes"))
    if media_type == MediaType.ANIME and "imdb" not in ratings and isinstance(r.get("mal"), dict) \
            and r["mal"].get("rating"):
        ratings["imdb"] = RatingReading(r["mal"]["rating"], fallback=True, source="mal")  # the IMDb source holds MAL for anime
    return Title(
        media_type=media_type.value, title=details.get("title") or "", ids=raw_ids(details),
        en_title=details.get("en_title"), alt_titles=details.get("alt_titles"),
        year=_int(details.get("year")), released_on=released_on(details), poster=poster_url(details.get("poster")),
        banner=fanart_url(details.get("fanart")), overview=details.get("overview"), genres=_detail_genres(details),
        network=details.get("network"), runtime=_int(details.get("runtime")), status=details.get("status"),
        total_episodes=details.get("total_episodes"), ratings=ratings,
        related=extract_sequels(details) if media_type == MediaType.ANIME else None,
        extra={"record": details},
    )


def title_names(show: Show, details: Dict[str, Any]) -> Optional[Tuple[Optional[str], List[str]]]:
    return _title_names(show, details_title(details, show.media_type))


def parse_episodes(raw: List[Dict[str, Any]], media: str) -> List[Episode]:
    """SIMKL's episode list (media: tv | anime): episodes only, numbered seasons (anime without one: season 1)."""
    eps = []
    for ep in raw:
        if ep.get("type") not in (None, "episode"):
            continue
        season = ep.get("season")
        number = ep.get("episode") if ep.get("episode") is not None else ep.get("number")
        if season is None and media == "anime":
            season = 1
        if season is None or number is None or int(season) <= 0:
            continue
        eps.append(Episode(season=int(season), number=int(number), title=ep.get("title"),
                           air_date=local_day(ep.get("date"), clock.tz()), air_at=utc_instant(ep.get("date")),
                           ids=normal_ids({"simkl": (ep.get("ids") or {}).get("simkl_id")})))
    return eps


# ---------------------------------------------------------------- catalogue records: search, trending, related


def _catalog_ratings(obj: Dict[str, Any]) -> Dict[str, RatingReading]:
    ratings = obj.get("ratings") or {}
    out: Dict[str, RatingReading] = {}
    if isinstance(ratings.get("imdb"), dict):
        out["imdb"] = RatingReading(ratings["imdb"].get("rating"), ratings["imdb"].get("votes"), source="imdb")
    if isinstance(ratings.get("simkl"), dict):
        out["simkl"] = RatingReading(ratings["simkl"].get("rating"), ratings["simkl"].get("votes"))
    return out


def catalog_item(raw: Dict[str, Any], media_type: str) -> Optional[Title]:
    """A trending or recommendation record; None without a title. Title.extra has rank and watchers."""
    obj = item_obj(raw)
    if not obj.get("title"):
        return None
    year = obj.get("year")
    if not year and obj.get("release_date"):
        m = re.search(r"(19|20)\d{2}", str(obj["release_date"]))  # trending files use MM/DD/YYYY
        year = m.group(0) if m else None
    ids = obj.get("ids") or {}
    try:
        tmdb_id = int(ids["tmdb"]) if ids.get("tmdb") else None
    except (TypeError, ValueError):
        tmdb_id = None
    return Title(
        media_type=media_type, title=obj.get("title"), ids=normal_ids({"simkl": extract_simkl_id(obj), "tmdb": tmdb_id}),
        year=_int(year), released_on=released_on(obj), poster=poster_url(obj.get("poster")),
        overview=obj.get("overview"),
        network=obj.get("network"), genres=obj.get("genres") or [], ratings=_catalog_ratings(obj),
        extra={"rank": raw.get("rank") or obj.get("rank"), "watchers": raw.get("watched") or obj.get("watched")},
    )


def search_title(item: Dict[str, Any]) -> Title:
    """A search result (SimklClient.search, already given 'media_type' and SIMKL's id in 'ids'). Title.extra has
    the record itself under "record" (what library.merge_details reads) and its raw fields."""
    ratings = _catalog_ratings(item)
    mal = (item.get("ratings") or {}).get("mal")
    if item.get("media_type") == "anime" and not (ratings.get("imdb") and ratings["imdb"].value) \
            and isinstance(mal, dict) and mal.get("rating"):
        ratings["imdb"] = RatingReading(mal["rating"], fallback=True, source="mal")  # the IMDb source holds MAL for anime
    return Title(
        media_type=item["media_type"], title=item.get("title") or "", ids=normal_ids(item.get("ids") or {}),
        en_title=item.get("en_title") or item.get("title_en"), alt_titles=item.get("alt_titles"),
        year=_int(item.get("year")), released_on=released_on(item), poster=poster_url(item.get("poster")), banner=fanart_url(item.get("fanart")),
        overview=item.get("overview"), genres=_detail_genres(item), network=item.get("network"),
        runtime=_int(item.get("runtime")),
        status=item.get("status"), total_episodes=item.get("total_episodes"), ratings=ratings,
        extra={"record": item},
    )


# ---------------------------------------------------------------- schedule


def _is_midnight(value: str) -> bool:
    """The time of day in a calendar file's date-time is exactly 00:00:00 (in the file's own offset): SIMKL writes that
    when it knows the day and not the time (most of the 8 % of TV entries at midnight, and every anime the airing
    list gives no time: "date": null there, 00:00:00+09:00 in the file)."""
    return len(value) >= 19 and value[11:19] == "00:00:00"


def calendar_file_entries(items: Any, media: str) -> List[ScheduledEpisode]:
    """Upcoming episodes from SIMKL's public calendar file of `media` ("tv" or "anime", data.simkl.in/calendar/*.json):
    one entry per episode, for every title SIMKL knows. An entry with a time of day gives the moment (`air_at`, and the
    household's day of it); one at midnight gives only the day (a TV entry: the day as written; an anime entry: the
    household's day of its Tokyo midnight, as the airing list's real midnights always were). The same instants as
    the airing list's for the episodes both have (checked on the 2026-11-26 samples: 9 of 9)."""
    entries: List[ScheduledEpisode] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        sid = extract_simkl_id(item)
        ep = item.get("episode") if isinstance(item.get("episode"), dict) else {}
        value = item.get("date")
        if not sid or not isinstance(value, str) or ep.get("episode") is None:
            continue
        try:
            number, season = int(ep["episode"]), int(ep.get("season") or 1)
        except (TypeError, ValueError):
            continue
        placeholder = _is_midnight(value)
        if placeholder and media == "tv":
            day = iso_date(value[:10])
        else:
            day = local_day(value, clock.tz())
        if not day:
            continue
        entries.append(ScheduledEpisode(media_type=None, ids={"simkl": sid}, season=season, number=number,
                                        title=None, air_date=day, air_at=None if placeholder else utc_instant(value)))
    return entries
