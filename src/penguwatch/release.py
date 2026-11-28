"""Whether an episode has aired and whether a title is out yet: one rule each, as Python and as SQL, so a sort, a
card, a count and Tonight's Pick always agree.

An episode has aired iff (its instant `air_at` is known and is at or before now) or (it has no instant and its
`air_date` is on or before today in the household's zone): `episode_aired` and `aired_sql`. An instant is a UTC
string `YYYY-MM-DDTHH:MM:SSZ` (`utc_instant`), so strings compare as moments.

The rule for a title (the household's "today", from penguwatch.clock, and `now` are passed in):

1. the title's first release date (`shows.released_on`) is known: out iff it is on or before today;
2. otherwise out iff someone has watched an episode of it, or it has an episode that has aired (the rule above), or it
   has aired episodes and a year that is this year or earlier;
3. otherwise not out.

`has_aired` is the evidence an enrichment needs before it may claim a title has aired episodes (a stricter question:
a title of this year without a date is not shown to have aired anything). Pure functions: no I/O.
"""

import re
from datetime import date, datetime, timezone, tzinfo
from typing import Any, List, Optional, Tuple

_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})", re.ASCII)


def iso_date(value: Any) -> Optional[str]:
    """YYYY-MM-DD from an ISO date or date-time string ("2027-10-01T00:00:00Z"); None for anything else."""
    if not isinstance(value, str):
        return None
    m = _ISO_DATE.match(value.strip())
    if not m:
        return None
    try:
        date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return m.group(0)


def local_day(value: Any, zone: tzinfo) -> Optional[str]:
    """YYYY-MM-DD in the household's zone. A date-time with an offset ("2026-11-26T00:00:00+09:00", midnight in
    Tokyo) is the moment it airs, so it becomes that moment's date in `zone` (25 Nov in New York); cutting it to its
    first ten characters would date it a day late. A plain date, or a date-time without an offset, keeps its date."""
    day = iso_date(value)
    if day is None:
        return None
    text = value.strip()
    if len(text) <= 10:
        return day
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return day
    if moment.tzinfo is None:
        return day
    return moment.astimezone(zone).date().isoformat()


INSTANT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utc_instant(value: Any) -> Optional[str]:
    """The UTC instant ("2026-11-26T15:26:00Z") of a date-time with an offset ("2026-11-27T00:26:00+09:00", "...Z");
    None for a plain date, a date-time without an offset (no moment to speak of) or anything else."""
    if not isinstance(value, str) or iso_date(value) is None:
        return None
    text = value.strip()
    if len(text) <= 10:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(timezone.utc).strftime(INSTANT_FORMAT)


def instant_stamp(moment: datetime) -> str:
    """`moment` (timezone-aware) as an instant string, to the second."""
    return moment.astimezone(timezone.utc).strftime(INSTANT_FORMAT)


def episode_aired(air_at: Optional[str], air_date: Optional[str], now_at: str, today: str) -> bool:
    """The "has it aired" rule: the instant when it is known, else the date. `now_at` is `instant_stamp` of now,
    `today` the household's date (YYYY-MM-DD)."""
    if air_at:
        return air_at <= now_at
    return bool(air_date) and air_date[:10] <= today


def _aired_columns(at: str, day: str) -> str:
    """The rule on two columns. `day < date(?, '+1 day')` is "the first ten characters are on or before today" for a
    date or a date-time alike (as `air_date[:10] <= today` in `episode_aired`), written on the bare column so an
    index on it still serves the range."""
    return f"(({at} IS NOT NULL AND {at} <= ?) OR ({at} IS NULL AND {day} > '' AND {day} < date(?, '+1 day')))"


def aired_sql(alias: str = "e") -> str:
    """The rule as an SQL condition on the episodes row `alias`; two parameters follow, in this order: now (an instant
    string), today (YYYY-MM-DD)."""
    a = f"{alias}." if alias else ""
    return _aired_columns(f"{a}air_at", f"{a}air_date")


def aired_sql_next(alias: str = "s") -> str:
    """The same rule on a title's next episode (`next_episode_air_at`, `next_episode_air_date` of the shows row
    `alias`, "" for none); the same two parameters."""
    a = f"{alias}." if alias else ""
    return _aired_columns(f"{a}next_episode_air_at", f"{a}next_episode_air_date")


def _first_aired(first_episode_on: Optional[str], first_episode_at: Optional[str], today: date,
                 now: Optional[datetime]) -> bool:
    """Whether the earliest dated episode has aired: `first_episode_at` is the earliest instant among the episodes that
    have one, `first_episode_on` the earliest date among those that have none (each None: there is none)."""
    if first_episode_on and first_episode_on[:10] <= today.isoformat():
        return True
    return bool(first_episode_at and first_episode_at <= instant_stamp(now or datetime.now(timezone.utc)))


def is_out(released_on: Optional[str], first_episode_on: Optional[str], aired_episodes: int, year: Optional[int],
           today: date, watched_episodes: int = 0, first_episode_at: Optional[str] = None,
           now: Optional[datetime] = None) -> bool:
    """The "is it out" rule. `first_episode_on`: the earliest air date among the title's episodes that have no
    instant, `first_episode_at` the earliest instant among those that have one (None: none)."""
    day = today.isoformat()
    if released_on:
        return released_on <= day
    if watched_episodes and watched_episodes > 0:  # a title added by hand, without a year or dates, being watched
        return True
    if _first_aired(first_episode_on, first_episode_at, today, now):
        return True
    return bool(aired_episodes and aired_episodes > 0 and year is not None and year <= today.year)


def has_aired(released_on: Optional[str], first_episode_on: Optional[str], year: Optional[int], today: date,
              first_episode_at: Optional[str] = None, now: Optional[datetime] = None) -> bool:
    """Evidence that a title has aired: its first release is today or earlier; with no release date, an episode
    that aired, or a year before this one."""
    day = today.isoformat()
    if released_on:
        return released_on <= day
    if _first_aired(first_episode_on, first_episode_at, today, now):
        return True
    return year is not None and year < today.year


def is_not_out(released_on: Optional[str], first_episode_on: Optional[str], first_episode_at: Optional[str],
               year: Optional[int], today: date) -> bool:
    """Evidence that a title is not out yet: its first release is after today; with no release date and no dated
    episode, no year or a year after this one. Not the negation of `is_out` (a title with neither kind of evidence
    is neither): used where "not out" lets a count be set back to zero."""
    if released_on:
        return released_on > today.isoformat()
    return not first_episode_on and not first_episode_at and (year is None or year > today.year)


def out_sql(today: date, alias: str = "s", now: Optional[datetime] = None) -> Tuple[str, List[Any]]:
    """(SQL expression, params): true (1) when the title of row `alias` is out, per `is_out`. The episode test is a
    range seek on idx_episodes_show_air / idx_episodes_show_air_at (0021, 0022)."""
    a = alias
    stamp = instant_stamp(now or datetime.now(timezone.utc))
    sql = (f"(CASE WHEN {a}.released_on IS NOT NULL THEN {a}.released_on <= ? "
           f"ELSE ({a}.watched_episodes > 0 OR EXISTS (SELECT 1 FROM episodes oe WHERE oe.show_id = {a}.id "
           f"AND {aired_sql('oe')}) OR ({a}.aired_episodes > 0 AND {a}.year IS NOT NULL AND {a}.year <= ?)) END)")
    return sql, [today.isoformat(), stamp, today.isoformat(), today.year]


def out_first_sql(today: date, alias: str = "s", now: Optional[datetime] = None) -> Tuple[str, List[Any]]:
    """An ORDER BY term that puts titles that are out (0) before those that are not (1)."""
    sql, params = out_sql(today, alias, now)
    return f"CASE WHEN {sql} THEN 0 ELSE 1 END", params


# The earliest air date among a title's episodes that have no instant, and the earliest instant among those that have
# one, as correlated subqueries of `shows s` (None: there is none); is_out takes both.
FIRST_EPISODE_SQL = ("(SELECT MIN(fe.air_date) FROM episodes fe WHERE fe.show_id = s.id AND fe.air_at IS NULL "
                     "AND fe.air_date > '')")
FIRST_EPISODE_AT_SQL = "(SELECT MIN(fe.air_at) FROM episodes fe WHERE fe.show_id = s.id)"
