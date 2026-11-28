"""How a catalogue title is shown by the API. (Adding a title is `penguwatch.sync.add_title.create_title`.)"""

from typing import Any, Dict

from penguwatch.drivers.base import Title
from penguwatch.textsearch import clean_en_title


def title_item(title: Title) -> Dict[str, Any]:
    """A catalogue title as the API shows a search result."""
    item: Dict[str, Any] = {
        "ids": dict(title.ids), "media_type": title.media_type, "title": title.title, "year": title.year,
        "poster": title.poster, "overview": title.overview, "network": title.network, "genres": list(title.genres),
        "status": title.status, "total_episodes": title.total_episodes, "runtime": title.runtime,
        "ratings": {source: {"rating": r.value, "votes": r.votes} for source, r in title.ratings.items()
                    if not r.fallback},
    }
    en_title = clean_en_title(title.title, title.en_title)
    if en_title:
        item["en_title"] = en_title
    return item
