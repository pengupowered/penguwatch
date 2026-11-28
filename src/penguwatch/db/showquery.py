"""The library query as one object: `ShowQuery` (filters, sort, paging), built by the library route, the counts route
and the MCP `search_library` tool, and turned into SQL by two small pure functions, `where` and `order_by`
(`DatabaseRepository.get_shows` runs them). No I/O here: what the statement needs from the clock or from the
household's current members is passed in.

The "interest" sort is not SQL: the statement orders by the default (priority) order and `rank_by_interest` re-orders the
list afterwards, so it lives here with the rest of the sorts.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, List, Optional, Sequence, Tuple

from penguwatch.db.services import EFFECTIVELY_ACTIVE_SQL
from penguwatch.db.titles import search_clause
from penguwatch.interest import TasteProfile, score
from penguwatch.models import MediaType, Priority, Show, ShowStatus
from penguwatch.ratings import BUILTIN_COLUMNS
from penguwatch.release import out_first_sql, out_sql

RATING_SORT_PREFIX = "rating:"


@dataclass
class ShowQuery:
    """Which titles, in which order, which page. Every field is optional; an empty query is the whole library in the
    default order."""

    service_id: Optional[str] = None  # "unassigned" / "none": titles with no service
    only_active_services: bool = False
    status: Optional[ShowStatus] = None
    priority: Optional[Priority] = None
    members: Sequence[str] = ()  # titles any of these member ids want
    shared: Optional[bool] = None  # True: two or more (current) people want it; False: one person alone
    search_query: Optional[str] = None
    # priority, <built-in source id>, title, next_air, recent, my_rating, rating:<source id>, interest
    sort_by: str = "priority"
    media_type: Optional[MediaType] = None
    min_ratings: Sequence[Tuple[str, float]] = ()  # (source id, lowest value): titles rated at least that
    released: Optional[bool] = None  # True: only titles that are out (release.out_sql); False: only those not out
    # applied to the list the statement returns (not SQL): the page, and the ready-to-binge filter before it
    ready_to_binge: Optional[bool] = None
    limit: Optional[int] = None
    offset: int = 0

    def __post_init__(self):
        self.members = tuple(dict.fromkeys(self.members or ()))
        self.min_ratings = tuple(self.min_ratings or ())

    @property
    def rating_sort(self) -> Optional[str]:
        """The source id of a `rating:<source>` sort, else None."""
        return self.sort_by[len(RATING_SORT_PREFIX):] if self.sort_by.startswith(RATING_SORT_PREFIX) else None

    @property
    def rating_sources(self) -> List[str]:
        """Every rating source id the query names (the minimums and the sort): to be checked against the sources."""
        return [s for s, _ in self.min_ratings] + ([self.rating_sort] if self.rating_sort else [])

    @property
    def by_interest(self) -> bool:
        return self.sort_by == "interest"

    @property
    def paged(self) -> bool:
        return self.limit is not None or bool(self.offset)

    def after_query(self, shows: List[Show]) -> Tuple[List[Show], int]:
        """The ready-to-binge filter and then the page, over the list the statement (and the interest ranking) gave;
        with the size of the list before the page."""
        if self.ready_to_binge is not None:
            shows = [s for s in shows if s.is_ready_to_binge == self.ready_to_binge]
        total = len(shows)
        if self.paged:
            shows = shows[self.offset:self.offset + self.limit] if self.limit is not None else shows[self.offset:]
        return shows, total


@dataclass
class Where:
    """The parts of the library statement before the order: a join (or ""), conditions (ANDed) and their parameters."""

    join: str = ""
    conditions: List[str] = field(default_factory=list)
    params: List[Any] = field(default_factory=list)

    def sql(self) -> str:
        """` JOIN ...` and ` WHERE ...` to follow `SELECT s.* FROM shows s`."""
        return self.join + (" WHERE " + " AND ".join(self.conditions) if self.conditions else "")


def current_members_sql(current_members: Optional[Sequence[str]]) -> Tuple[str, List[Any]]:
    """(" AND h.member_id IN (...)" restricting to the current members, its params); empty when none are known."""
    if current_members is None:
        return "", []
    return f" AND h.member_id IN ({', '.join('?' for _ in current_members)})", list(current_members)


def where(q: ShowQuery, today: date, current_members: Optional[Sequence[str]] = None) -> Where:
    """The filters of `q` as SQL on `shows s`. `today`: the household's date (for `released`); `current_members`: the
    household's current member ids (None: not known), which a title's wanters are counted among."""
    w = Where()
    if q.only_active_services:
        w.join = " JOIN services svc ON s.service_id = svc.id"
        w.conditions.append(EFFECTIVELY_ACTIVE_SQL)
    elif q.service_id:
        if q.service_id in ("unassigned", "none"):
            w.conditions.append("s.service_id IS NULL")
        else:
            w.conditions.append("s.service_id = ?")
            w.params.append(q.service_id)
    if q.status:
        w.conditions.append("s.status = ?")
        w.params.append(q.status.value)
    if q.priority:
        w.conditions.append("s.priority = ?")
        w.params.append(q.priority.value)
    members = list(q.members)
    if members:
        only, only_params = current_members_sql(current_members)
        w.conditions.append(f"EXISTS (SELECT 1 FROM show_household h WHERE h.show_id = s.id AND h.member_id IN "
                            f"({', '.join('?' for _ in members)}){only})")
        w.params.extend(members + only_params)
    if q.shared is not None:
        only, only_params = current_members_sql(current_members)
        w.conditions.append(f"(SELECT COUNT(*) FROM show_household h WHERE h.show_id = s.id{only}) "
                            + (">= 2" if q.shared else "<= 1"))
        w.params.extend(only_params)
    if q.media_type:
        w.conditions.append("COALESCE(s.media_type, 'show') = ?")
        w.params.append(q.media_type.value)
    if q.released is not None:
        out, out_params = out_sql(today)
        w.conditions.append(f"COALESCE({out}, 0) = {1 if q.released else 0}")
        w.params.extend(out_params)
    if q.search_query:
        clause, clause_params = search_clause(q.search_query)
        w.conditions.append(clause)
        w.params.extend(clause_params)
    for source, lowest in q.min_ratings:
        if source in BUILTIN_COLUMNS:
            w.conditions.append(f"s.{BUILTIN_COLUMNS[source]} >= ?")  # column names come from BUILTIN_COLUMNS only
            w.params.append(lowest)
        else:
            w.conditions.append(
                "EXISTS (SELECT 1 FROM title_ratings r WHERE r.show_id = s.id AND r.source_id = ? AND r.value >= ?)")
            w.params.extend([source, lowest])
    return w


def order_by(q: ShowQuery, today: date, now: datetime) -> Tuple[str, List[Any]]:
    """` ORDER BY ...` for `q.sort_by` and its parameters. Hype is meaningless before release: in every rating sort (and
    as the priority's tie-break) the titles that are out come first, each group in the order of its sort. The
    "interest" sort has the default order here (`rank_by_interest` re-orders the list afterwards). Every order ends with
    the title's id, so titles that tie on everything else keep one order and offset paging never skips or repeats one."""
    out_first, out_params = out_first_sql(today, now=now)
    sort_by, rating_sort = q.sort_by, q.rating_sort
    if rating_sort:
        if rating_sort in BUILTIN_COLUMNS:
            return (f" ORDER BY {out_first}, s.{BUILTIN_COLUMNS[rating_sort]} DESC NULLS LAST, s.title ASC, s.id ASC",
                    list(out_params))
        return (f" ORDER BY {out_first}, (SELECT r.value FROM title_ratings r WHERE r.show_id = s.id "
                "AND r.source_id = ?) DESC NULLS LAST, s.title ASC, s.id ASC", [*out_params, rating_sort])
    if sort_by in BUILTIN_COLUMNS:
        # a built-in source, then the built-in sources listed after it break ties (column names: BUILTIN_COLUMNS)
        columns = list(BUILTIN_COLUMNS.values())
        order = columns[columns.index(BUILTIN_COLUMNS[sort_by]):]
        return (f" ORDER BY {out_first}, " + ", ".join(f"s.{c} DESC NULLS LAST" for c in order) + ", s.title ASC, s.id ASC",
                list(out_params))
    if sort_by == "my_rating":
        return " ORDER BY s.user_rating DESC NULLS LAST, s.imdb_rating DESC NULLS LAST, s.title ASC, s.id ASC", []
    if sort_by == "title":
        return " ORDER BY s.title ASC, s.id ASC", []
    if sort_by == "next_air":
        return " ORDER BY s.next_episode_air_date ASC NULLS LAST, s.title ASC, s.id ASC", []
    if sort_by == "recent":
        return " ORDER BY s.last_watched_at DESC NULLS LAST, s.updated_at DESC, s.id ASC", []
    return f"""
            ORDER BY
                CASE s.priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END,
                {out_first},
                s.imdb_rating DESC NULLS LAST,
                s.title ASC,
                s.id ASC
            """, list(out_params)


def rank_by_interest(shows: List[Show], profile: TasteProfile, household_size: int) -> List[Show]:
    """Attach the likely-interest score (`profile` is built from the whole library) and order by it, titles that are not
    out yet last: their score rests on a handful of early votes."""
    for show in shows:
        show.interest_score, show.interest_reasons = score(show, profile, household_size)
    return sorted(shows, key=lambda s: (not s.is_released, -(s.interest_score or 0), -(s.imdb_rating or 0.0), s.title))
