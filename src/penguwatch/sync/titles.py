"""Catalogue details merged into a stored title: the columns enrichment changes. Pure functions: no I/O. The
neutral-to-stored helpers both the drivers and the engine use are in penguwatch.neutral.titles."""

import json
from typing import Any, Dict, Optional

from penguwatch import clock
from penguwatch.drivers.base import Title
from penguwatch.models import MediaType, Show
from penguwatch.neutral.titles import ratings_columns, sequel_record
from penguwatch.release import has_aired, is_not_out


def _text_fields(show: Show, t: Title) -> Dict[str, Any]:
    """Network (always) plus overview / banner / poster (only when the show has none)."""
    fields: Dict[str, Any] = {}
    if t.network:
        fields["network"] = t.network
    if t.overview and not show.overview:
        fields["overview"] = t.overview
    if t.banner and not show.banner:
        fields["banner"] = t.banner
    if t.poster and not show.poster:
        fields["poster"] = t.poster
    return fields


def _release(show: Show, t: Title) -> Dict[str, Any]:
    """When the title first came out (the catalogue's date wins: a premiere moves)."""
    return {"released_on": t.released_on} if t.released_on else {}


def _aired(show: Show, t: Title, released_on: Optional[str]) -> Optional[int]:
    """The aired-episode count a catalogue's details justify, None to leave it as it is. Details give totals, not
    what has aired: a title claims aired episodes only with evidence that it aired (its first release, an episode
    date, a year before this one). An unannounced or future title that shows aired episodes nobody watched has none."""
    today = clock.today()
    released_on = released_on or show.released_on
    year = t.year or show.year
    out = has_aired(released_on, show.first_episode_on, year, today, show.first_episode_at, clock.utc_now())
    if show.media_type != MediaType.MOVIE and show.total_episodes == 0 and t.total_episodes:
        return t.total_episodes if out else 0
    not_out = is_not_out(released_on, show.first_episode_on, show.first_episode_at, year, today)
    if show.media_type == MediaType.MOVIE:
        return 1 if out else (0 if not_out and show.watched_episodes == 0 else None)
    if not_out and show.aired_episodes > 0 and show.watched_episodes == 0:
        return 0  # counted before anything said the title is out (0021)
    return None


def _run_info(show: Show, t: Title) -> Dict[str, Any]:
    """Runtime, ended flag and episode totals."""
    fields: Dict[str, Any] = {}
    if t.runtime:
        fields["runtime_minutes"] = t.runtime
    if t.status and show.media_type != MediaType.MOVIE:
        fields["is_ended"] = 1 if str(t.status).lower() == "ended" else 0
    if show.total_episodes == 0 and t.total_episodes:
        fields["total_episodes"] = t.total_episodes
    aired = _aired(show, t, t.released_on)
    if aired is not None and aired != show.aired_episodes:
        fields["aired_episodes"] = aired
    return fields


def _genres_and_ids(show: Show, t: Title) -> Dict[str, Any]:
    """Genres merged with the existing ones, and external ids the show lacks."""
    fields: Dict[str, Any] = {}
    if t.genres:
        fields["genres_json"] = json.dumps(list(dict.fromkeys(list(show.genres) + list(t.genres))))
    missing = {k: v for k, v in t.ids.items() if k not in show.ids}
    if missing:
        fields["ids"] = missing
    return fields


def merge_title(show: Show, title: Optional[Title]) -> Dict[str, Any]:
    """The columns a catalogue's details of `show` should change (empty when there are none)."""
    if title is None:
        return {}
    fields: Dict[str, Any] = {}
    fields.update(_text_fields(show, title))
    fields.update(_release(show, title))
    fields.update(_run_info(show, title))
    fields.update(_genres_and_ids(show, title))
    fields.update(ratings_columns(title, show))
    if show.media_type == MediaType.ANIME and title.related is not None:
        fields["sequels_json"] = json.dumps([sequel_record(r) for r in title.related])
    return fields
