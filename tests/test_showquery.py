"""ShowQuery, where() and order_by(): the library query as data, tested without a database (the statements they build
are run by tests/test_api.py, test_ratings.py, test_released_first.py and the show-cache tests)."""

from datetime import date, datetime, timezone

import pytest

from penguwatch.db.showquery import ShowQuery, current_members_sql, order_by, rank_by_interest, where
from penguwatch.interest import build_profile
from penguwatch.models import MediaType, Priority, Show, ShowStatus

TODAY = date(2026, 11, 27)
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def test_an_empty_query_has_no_filter_and_the_priority_order():
    w = where(ShowQuery(), TODAY)
    assert (w.join, w.conditions, w.params, w.sql()) == ("", [], [], "")
    sql, params = order_by(ShowQuery(), TODAY, NOW)
    assert "CASE s.priority WHEN 'high'" in sql and params == ["2026-11-27", "2026-11-27T12:00:00Z", "2026-11-27", 2026]


@pytest.mark.parametrize("fields, condition, params", [
    ({"service_id": "netflix"}, "s.service_id = ?", ["netflix"]),
    ({"service_id": "unassigned"}, "s.service_id IS NULL", []),
    ({"service_id": "none"}, "s.service_id IS NULL", []),
    ({"status": ShowStatus.WATCHING}, "s.status = ?", ["watching"]),
    ({"priority": Priority.HIGH}, "s.priority = ?", ["high"]),
    ({"media_type": MediaType.ANIME}, "COALESCE(s.media_type, 'show') = ?", ["anime"]),
    ({"min_ratings": [("imdb", 7.5)]}, "s.imdb_rating >= ?", [7.5]),
    ({"min_ratings": [("critics", 60.0)]},
     "EXISTS (SELECT 1 FROM title_ratings r WHERE r.show_id = s.id AND r.source_id = ? AND r.value >= ?)",
     ["critics", 60.0]),
])
def test_each_filter_is_one_condition(fields, condition, params):
    w = where(ShowQuery(**fields), TODAY)
    assert w.conditions == [condition] and w.params == params and w.join == ""


def test_active_services_join_and_win_over_a_service_id():
    w = where(ShowQuery(only_active_services=True, service_id="netflix"), TODAY)
    assert "JOIN services svc" in w.join and len(w.conditions) == 1 and w.params == []
    assert w.sql().startswith(" JOIN services svc ON s.service_id = svc.id WHERE ")


def test_members_are_deduplicated_and_limited_to_the_current_members():
    q = ShowQuery(members=["person1", "person2", "person1"])
    assert q.members == ("person1", "person2")
    w = where(q, TODAY, ["person1", "person3"])
    assert w.params == ["person1", "person2", "person1", "person3"]
    assert w.conditions[0].endswith("h.member_id IN (?, ?) AND h.member_id IN (?, ?))")
    assert where(q, TODAY, None).params == ["person1", "person2"]  # current members not known: no restriction


def test_shared_counts_the_current_members():
    assert where(ShowQuery(shared=True), TODAY, ["a", "b"]).conditions[0].endswith("AND h.member_id IN (?, ?)) >= 2")
    w = where(ShowQuery(shared=False), TODAY, ["a"])
    assert w.conditions[0].endswith("IN (?)) <= 1") and w.params == ["a"]


def test_released_uses_the_one_out_rule_with_todays_date():
    for flag, tail in ((True, ", 0) = 1"), (False, ", 0) = 0")):
        w = where(ShowQuery(released=flag), TODAY)
        assert w.conditions[0].endswith(tail) and w.params[0] == "2026-11-27" and w.params[-1] == 2026


def test_search_adds_the_text_clause_and_filters_are_anded_in_a_fixed_order():
    w = where(ShowQuery(status=ShowStatus.PLANTOWATCH, search_query="dark", min_ratings=[("imdb", 5.0)]), TODAY)
    assert len(w.conditions) == 3 and w.conditions[0] == "s.status = ?" and w.conditions[-1] == "s.imdb_rating >= ?"
    assert w.params[0] == "plantowatch" and w.params[-1] == 5.0
    assert w.sql().count(" AND ") >= 2 and w.sql().startswith(" WHERE ")


@pytest.mark.parametrize("sort_by, expected", [
    ("title", " ORDER BY s.title ASC, s.id ASC"),
    ("next_air", " ORDER BY s.next_episode_air_date ASC NULLS LAST, s.title ASC, s.id ASC"),
    ("recent", " ORDER BY s.last_watched_at DESC NULLS LAST, s.updated_at DESC, s.id ASC"),
    ("my_rating", " ORDER BY s.user_rating DESC NULLS LAST, s.imdb_rating DESC NULLS LAST, s.title ASC, s.id ASC"),
])
def test_plain_sorts_take_no_parameters(sort_by, expected):
    assert order_by(ShowQuery(sort_by=sort_by), TODAY, NOW) == (expected, [])


def test_a_built_in_rating_sort_puts_titles_out_first_then_ties_by_the_sources_after_it():
    sql, params = order_by(ShowQuery(sort_by="imdb"), TODAY, NOW)
    assert sql.startswith(" ORDER BY CASE WHEN ") and "s.imdb_rating DESC NULLS LAST, " in sql and sql.endswith("s.title ASC, s.id ASC")
    assert len(params) == 4
    by_rating, _ = order_by(ShowQuery(sort_by="rating:imdb"), TODAY, NOW)
    assert by_rating.endswith("s.imdb_rating DESC NULLS LAST, s.title ASC, s.id ASC")


@pytest.mark.parametrize("sort_by", ["priority", "interest", "title", "next_air", "recent", "my_rating", "imdb", "simkl",
                                     "rating:imdb", "rating:critics"])
def test_every_order_ends_with_the_title_id(sort_by):
    """Titles that tie on every sort column keep one order between two pages, so offset paging cannot skip or repeat a
    title when a sync changes the list in between."""
    sql, _ = order_by(ShowQuery(sort_by=sort_by), TODAY, NOW)
    assert " ".join(sql.split()).endswith(", s.id ASC"), sql


def test_a_custom_source_sort_names_the_source_as_the_last_parameter():
    q = ShowQuery(sort_by="rating:critics", min_ratings=[("letterboxd", 3.0)])
    sql, params = order_by(q, TODAY, NOW)
    assert "r.source_id = ?" in sql and params[-1] == "critics" and len(params) == 5
    assert q.rating_sort == "critics" and q.rating_sources == ["letterboxd", "critics"]


def test_interest_is_not_a_sql_sort():
    q = ShowQuery(sort_by="interest")
    assert q.by_interest and order_by(q, TODAY, NOW) == order_by(ShowQuery(), TODAY, NOW)


def test_current_members_sql():
    assert current_members_sql(None) == ("", [])
    assert current_members_sql(["a", "b"]) == (" AND h.member_id IN (?, ?)", ["a", "b"])


def _show(i, **kw):
    return Show(**{"id": i, "title": f"T{i}", **kw})


def test_after_query_filters_then_pages_and_reports_the_size_before_the_page():
    shows = [_show(i) for i in range(1, 8)]
    assert ShowQuery().after_query(shows) == (shows, 7)
    assert ShowQuery(limit=3).after_query(shows) == (shows[:3], 7)
    assert ShowQuery(limit=3, offset=5).after_query(shows) == (shows[5:], 7)
    assert ShowQuery(offset=6).after_query(shows) == (shows[6:], 7)
    assert not ShowQuery().paged and ShowQuery(offset=1).paged and ShowQuery(limit=1).paged
    ready = [_show(1, total_episodes=3, aired_episodes=3, released_on="2020-01-01"), _show(2)]
    got, total = ShowQuery(ready_to_binge=True).after_query(ready)
    assert [s.id for s in got] == [s.id for s in ready if s.is_ready_to_binge] and total == len(got)
    got, total = ShowQuery(ready_to_binge=False, limit=1).after_query(ready)
    assert total == len([s for s in ready if not s.is_ready_to_binge])


def test_rank_by_interest_puts_titles_not_out_last_and_attaches_the_score():
    shows = [_show(1, title="Hype", imdb_rating=10.0, imdb_votes=3, released_on="2999-01-01"),
             _show(2, title="Fine", imdb_rating=7.0, imdb_votes=50000, released_on="2020-01-01")]
    ranked = rank_by_interest(shows, build_profile([]), 2)
    assert [s.title for s in ranked] == ["Fine", "Hype"] and all(s.interest_score is not None for s in ranked)
