"""How aggressive the background upkeep is: the pause between per-title requests, how many titles one pass handles,
and how old a stored detail or episode list may get before it is fetched again.

Three presets (Settings > Sync > "How aggressive"), each a row of numbers, and four optional single numbers that win
over the preset's (Settings > Advanced; empty takes the preset's). Normal is the pace the app had before the setting
existed. There are no parallel requests in any preset: the pause between requests, not the network, is what limits
the speed (an answer takes 0.05 to 0.2 s).

`pace_from_options` reads the driver's live options object on every pass, so a change on the Settings page applies to
the next request.
"""

from dataclasses import dataclass, replace
from typing import Any, Dict, Optional

NORMAL_PAUSE_S = 0.5  # Normal's pause (sync/enrich.py CALL_SPACING_S is the value actually used; tests zero it)


@dataclass(frozen=True)
class Pace:
    name: str
    pause_x: float            # the pause as a multiple of Normal's (sync/enrich.py CALL_SPACING_S)
    details_per_pass: int     # titles whose details are fetched per pass
    lists_per_pass: int       # titles whose episode lists are fetched per pass
    new_titles_delta: int     # titles an ordinary pull brought in or changed, filled in right after it
    new_titles_full: int      # the same after a first or full import
    age_percent: int          # how old (in per cent of today's ages) a stored detail or list may get
    pause_override_s: Optional[float] = None

    def pause_seconds(self, base: float = NORMAL_PAUSE_S) -> float:
        """The pause between two requests of one pass; `base` is Normal's pause."""
        return self.pause_override_s if self.pause_override_s is not None else base * self.pause_x

    def age(self, hours: float) -> float:
        """A refresh age in hours, scaled by the preset (and the override)."""
        return hours * self.age_percent / 100.0


PRESETS: Dict[str, Pace] = {
    "gentle": Pace("gentle", pause_x=2.0, details_per_pass=10, lists_per_pass=10, new_titles_delta=40,
                   new_titles_full=250, age_percent=200),
    "normal": Pace("normal", pause_x=1.0, details_per_pass=25, lists_per_pass=25, new_titles_delta=80,
                   new_titles_full=500, age_percent=100),
    "fast": Pace("fast", pause_x=0.4, details_per_pass=60, lists_per_pass=60, new_titles_delta=120,
                 new_titles_full=800, age_percent=50),
}
NORMAL = PRESETS["normal"]


def pace_from_options(options: Any) -> Pace:
    """The preset `options.sync_pace` names, with the single numbers that are set laid over it."""
    pace = PRESETS.get(getattr(options, "sync_pace", "normal"), NORMAL)
    changes: Dict[str, Any] = {}
    for field, option in (("pause_override_s", "call_pause_seconds"), ("details_per_pass", "details_per_pass"),
                          ("lists_per_pass", "episode_lists_per_pass"), ("age_percent", "refresh_age_percent")):
        value = getattr(options, option, None)
        if value is not None:
            changes[field] = value
    return replace(pace, **changes) if changes else pace


def jitter(key: int) -> float:
    """A fixed fraction in [0, 1) per title (its id), so titles stamped in the same minute do not all fall due on the
    same day: a title's age is stretched by up to JITTER_SPREAD of itself."""
    return ((key * 2654435761) % 1000) / 1000.0


JITTER_SPREAD = 0.2
