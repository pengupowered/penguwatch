"""The table of 'has it aired' cases (tests/data/aired_rule_cases.json), run against the server's rule: the Python function and every SQL form
(`aired_sql`, `aired_sql_next`, the episode test inside `out_sql`, `is_out`) on the same rows.

The page has its own copy of the rule (`hasAired` in static/js/util.js, named in docs/ui.md as an intended client copy);
tests/ui/steps/upnext.mjs runs the same table against it in a browser, so the two cannot drift apart unnoticed.
"""

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest

from penguwatch.release import (FIRST_EPISODE_AT_SQL, FIRST_EPISODE_SQL, aired_sql, aired_sql_next, episode_aired,
                                instant_stamp, is_not_out, is_out, out_sql)

TABLE = json.loads((Path(__file__).parent / "data" / "aired_rule_cases.json").read_text(encoding="utf-8"))
CASES = [pytest.param(c, id=c["name"]) for c in TABLE["cases"]]


def test_the_table_has_cases_of_both_answers():
    assert len(TABLE["cases"]) >= 10
    assert {c["aired"] for c in TABLE["cases"]} == {True, False}


@pytest.mark.parametrize("case", CASES)
def test_the_server_rule_gives_the_tables_answer(case):
    now = instant_stamp(datetime.fromisoformat(TABLE["now"].replace("Z", "+00:00")))
    assert episode_aired(case["air_at"], case["air_date"], now, TABLE["today"]) is case["aired"]


NOW = datetime.fromisoformat(TABLE["now"].replace("Z", "+00:00"))
TODAY = date.fromisoformat(TABLE["today"])


def _db(case):
    """One title with one episode (and the same values as its next episode) holding the case's two columns."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE episodes (show_id INTEGER, air_date TEXT, air_at TEXT)")
    db.execute("INSERT INTO episodes VALUES (1, ?, ?)", (case["air_date"], case["air_at"]))
    db.execute("CREATE TABLE shows (id INTEGER PRIMARY KEY, released_on TEXT, aired_episodes INTEGER, year INTEGER, "
               "watched_episodes INTEGER DEFAULT 0, next_episode_air_date TEXT, next_episode_air_at TEXT)")
    db.execute("INSERT INTO shows (id, next_episode_air_date, next_episode_air_at) VALUES (1, ?, ?)",
               (case["air_date"], case["air_at"]))
    return db


@pytest.mark.parametrize("case", CASES)
def test_every_sql_form_gives_the_tables_answer(case):
    db, now = _db(case), instant_stamp(NOW)
    params = (now, TABLE["today"])
    assert bool(db.execute(f"SELECT {aired_sql('episodes')} FROM episodes", params).fetchone()[0]) is case["aired"]
    assert bool(db.execute(f"SELECT {aired_sql('')} FROM episodes", params).fetchone()[0]) is case["aired"]
    assert bool(db.execute(f"SELECT {aired_sql_next('s')} FROM shows s", params).fetchone()[0]) is case["aired"]
    assert bool(db.execute(f"SELECT {aired_sql_next('')} FROM shows", params).fetchone()[0]) is case["aired"]
    # a title with no release date, no year and nothing watched is out exactly when that episode has aired
    sql, out_params = out_sql(TODAY, now=NOW)
    assert bool(db.execute(f"SELECT {sql} FROM shows s", out_params).fetchone()[0]) is case["aired"]
    if case["air_at"] == "":
        return  # the SQL forms test `IS NULL`; no writer stores an empty instant (utc_instant gives None), so FIRST_EPISODE_* is not asked
    first_on = db.execute(f"SELECT {FIRST_EPISODE_SQL.replace('s.id', '1')} FROM shows s").fetchone()[0]
    first_at = db.execute(f"SELECT {FIRST_EPISODE_AT_SQL.replace('s.id', '1')} FROM shows s").fetchone()[0]
    assert is_out(None, first_on, 0, None, TODAY, 0, first_at, NOW) is case["aired"]


@pytest.mark.parametrize("released_on, first_on, first_at, year, expected", [
    ("2026-11-28", None, None, 2000, True),           # released after today
    ("2026-11-27", None, None, 2099, False),          # released today: out
    (None, None, None, None, True),                   # no evidence of any kind, no year
    (None, None, None, 2027, True),                   # a year after this one
    (None, None, None, 2026, False),                  # this year, nothing else: neither out nor known to be not out
    (None, "2026-11-30", None, 2099, False),          # it has a dated episode: not "no evidence"
    (None, None, "2026-11-30T00:00:00Z", None, False),
])
def test_is_not_out_is_the_evidence_a_title_is_not_out_yet(released_on, first_on, first_at, year, expected):
    assert is_not_out(released_on, first_on, first_at, year, TODAY) is expected
