"""Which episode lists are due, and how a schedule entry meets a stored episode: the pure rules (no database, no
engine), as tables. The engine-level behaviour is in test_sync_pace.py."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from penguwatch.db.shows import UpkeepTitle
from penguwatch.models import MediaType, ShowStatus
from penguwatch.sync.episode_lists import lists_due, next_episode_due, priority
from penguwatch.pace import PRESETS
from penguwatch.sync.schedule import has_aired, list_agrees, next_episode_changes

NOW = datetime(2026, 11, 26, 16, 0, tzinfo=timezone.utc)
TODAY = "2026-11-26"
S, MOVIE, ANIME = MediaType.SHOW, MediaType.MOVIE, MediaType.ANIME
W, P, H, C, D = (ShowStatus.WATCHING, ShowStatus.PLANTOWATCH, ShowStatus.HOLD, ShowStatus.COMPLETED,
                 ShowStatus.DROPPED)
ID = 1000  # jitter(1000) is 0.0: the age is exactly the base


def title(sid=ID, status=W, ended=False, listed=timedelta(0), media=S, next_at=None, next_date=None):
    return UpkeepTitle(id=sid, title=f"T{sid}", media_type=media, status=status, is_ended=ended, is_released=True,
                       released_on="2020-01-01", enriched_at=NOW.isoformat(),
                       episodes_synced_at=(NOW - listed).isoformat() if listed is not None else None,
                       next_episode_air_at=next_at, next_episode_air_date=next_date, ids={"simkl": sid})


def due(shows, covered=False, flagged=(), pace="normal", can_fetch=lambda s: True):
    return [s.id for s in lists_due(shows, NOW, TODAY, PRESETS[pace], covered, set(flagged), can_fetch)]


H1 = timedelta(hours=1)


@pytest.mark.parametrize("name, kwargs, covered, expected", [
    ("watching, 19 h old", dict(status=W, listed=19 * H1), False, False),
    ("watching, 21 h old", dict(status=W, listed=21 * H1), False, True),
    ("watching, 21 h old, calendar covers", dict(status=W, listed=21 * H1), True, False),
    ("watching, 2 days old, calendar covers", dict(status=W, listed=48 * H1), True, False),
    ("watching, 3.1 days old, calendar covers", dict(status=W, listed=74 * H1), True, True),
    ("never fetched", dict(status=W, listed=None), False, True),
    ("plan, 2.9 days", dict(status=P, listed=70 * H1), False, False),
    ("plan, 3.1 days", dict(status=P, listed=74 * H1), False, True),
    ("hold, 3.1 days", dict(status=H, listed=74 * H1), False, True),
    ("plan ended, 29 days", dict(status=P, ended=True, listed=29 * 24 * H1), False, False),
    ("plan ended, 31 days", dict(status=P, ended=True, listed=31 * 24 * H1), False, True),
    ("completed running, 3.9 days", dict(status=C, listed=94 * H1), False, False),
    ("completed running, 4.1 days", dict(status=C, listed=99 * H1), False, True),
    ("completed ended, 200 days", dict(status=C, ended=True, listed=200 * 24 * H1), False, False),
    ("dropped, never fetched", dict(status=D, listed=None), False, False),
    ("movie, never fetched", dict(media=MOVIE, listed=None), False, False),
    # the next episode's time has come: a watched show is fetched again after an hour, others wait for their age
    ("watching, next episode aired, list 2 h old", dict(status=W, listed=2 * H1, next_date="2026-11-26",
                                                         next_at="2026-11-26T15:00:00Z"), True, True),
    ("watching, next episode aired, list 30 min old", dict(status=W, listed=H1 / 2, next_date="2026-11-26",
                                                            next_at="2026-11-26T15:00:00Z"), True, False),
    ("watching, next episode not yet", dict(status=W, listed=2 * H1, next_date="2026-11-26",
                                             next_at="2026-11-26T17:00:00Z"), True, False),
    ("plan, next episode aired, list 2 h old", dict(status=P, listed=2 * H1, next_date="2026-11-26",
                                                     next_at="2026-11-26T15:00:00Z"), False, False),
])
def test_a_list_is_due_by_status_age_and_calendar(name, kwargs, covered, expected):
    assert (due([title(**kwargs)], covered=covered) == [ID]) is expected, name


def test_a_flagged_title_is_due_whatever_its_age_but_not_a_movie_or_one_no_catalogue_knows():
    fresh = title(status=C, ended=True, listed=H1)
    assert due([fresh]) == []
    assert due([fresh], flagged={ID}) == [ID]
    assert due([title(media=MOVIE, listed=None)], flagged={ID}) == []
    assert due([fresh], flagged={ID}, can_fetch=lambda s: False) == []


def test_the_preset_scales_the_ages():
    plan = title(status=P, listed=100 * H1)  # 4.2 days: due on Normal (3 days), not on Gentle (6), due on Fast (1.5)
    assert [due([plan], pace=p) == [ID] for p in ("gentle", "normal", "fast")] == [False, True, True]
    fresh = title(status=P, listed=30 * H1)  # 1.25 days
    assert [due([fresh], pace=p) == [ID] for p in ("gentle", "normal", "fast")] == [False, False, False]


def test_the_jitter_stretches_an_age_by_up_to_a_fifth():
    from penguwatch.pace import jitter
    sid = next(i for i in range(1, 2000) if jitter(i) > 0.9)  # about +18 %: 3 days become 3.54
    assert due([title(sid, status=P, listed=timedelta(days=3.3))]) == []
    assert due([title(sid, status=P, listed=timedelta(days=3.6))]) == [sid]
    assert due([title(ID, status=P, listed=timedelta(days=3.05))]) == [ID]


def test_the_order_is_flagged_first_then_watching_waiting_completed():
    shows = [title(1, status=C, listed=timedelta(days=9)), title(2, status=P, listed=timedelta(days=9)),
             title(3, status=W, listed=timedelta(days=9)), title(4, status=H, listed=timedelta(days=9)),
             title(5, status=C, listed=timedelta(days=9))]
    assert due(shows) == [3, 2, 4, 1, 5]
    assert due(shows, flagged={5}) == [5, 3, 2, 4, 1]
    assert priority(shows[0], {1}) < priority(shows[2], {1})


def test_next_episode_due_needs_a_stored_list_and_a_time_that_has_come():
    now_at = "2026-11-26T16:00:00Z"
    assert next_episode_due(title(next_at="2026-11-26T15:00:00Z", next_date="2026-11-26"), now_at, TODAY)
    assert not next_episode_due(title(next_at="2026-11-26T17:00:00Z", next_date="2026-11-26"), now_at, TODAY)
    assert next_episode_due(title(next_date="2026-11-25"), now_at, TODAY)  # a day only: its day has come
    assert not next_episode_due(title(), now_at, TODAY)
    assert not next_episode_due(title(listed=None, next_date="2026-11-25"), now_at, TODAY)


# --- the schedule's rules for an entry -------------------------------------------------------------------------------

def ep(air_at=None, air_date=None):
    return SimpleNamespace(air_at=air_at, air_date=air_date)


@pytest.mark.parametrize("stored, entry, agrees", [
    (None, ep("2026-12-01T01:00:00Z", "2026-12-01"), False),
    (ep("2026-12-01T01:00:00Z", "2026-12-01"), ep("2026-12-01T01:00:00Z", "2026-12-01"), True),
    (ep("2026-12-01T01:05:00Z", "2026-12-01"), ep("2026-12-01T01:00:00Z", "2026-12-01"), False),  # a time off
    (ep(None, "2026-12-01"), ep("2026-12-01T01:00:00Z", "2026-12-01"), False),  # the list has no time: sharpen it
    (ep(None, "2026-12-01"), ep(None, "2026-12-01"), True),
    (ep("2026-12-01T01:05:00Z", "2026-12-01T01:05:00Z"), ep(None, "2026-12-01"), True),  # a day only: the time falls on it
    (ep(None, "2026-12-02"), ep(None, "2026-12-01"), False),  # another day
    (ep(None, None), ep(None, "2026-12-01"), False),
])
def test_the_list_agrees_with_an_entry_on_the_time_or_for_a_day_only_entry_the_day(stored, entry, agrees):
    assert list_agrees(stored, entry) is agrees


def test_an_episode_has_aired_when_its_time_or_day_has_come_and_a_missing_one_has_not():
    now_at = "2026-11-26T16:00:00Z"
    assert has_aired(ep("2026-11-26T15:00:00Z", "2026-11-26"), now_at, TODAY)
    assert not has_aired(ep("2026-11-26T17:00:00Z", "2026-11-26"), now_at, TODAY)
    assert not has_aired(None, now_at, TODAY)


def test_an_entry_is_the_next_episode_when_it_is_sooner_than_the_stored_one_or_that_has_passed():
    show = SimpleNamespace(next_episode_air_date="2026-12-05")
    assert next_episode_changes(show, ep(air_date="2026-12-01"), TODAY)
    assert not next_episode_changes(show, ep(air_date="2026-12-09"), TODAY)
    assert not next_episode_changes(show, ep(air_date="2026-11-20"), TODAY)  # already past
    assert next_episode_changes(SimpleNamespace(next_episode_air_date=None), ep(air_date="2026-12-09"), TODAY)
    assert next_episode_changes(SimpleNamespace(next_episode_air_date="2026-11-01"), ep(air_date="2026-12-09"), TODAY)
