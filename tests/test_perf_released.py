"""Timing of the rating sorts with the "is it out" term at 5,000 titles: printed, never asserted. Skipped unless
PENGUWATCH_PERF=1 (scripts/test.sh --command env PENGUWATCH_PERF=1 python -m pytest -s tests/test_perf_released.py)."""

import os
import random
import time

import pytest

from penguwatch import clock
from penguwatch.db import shows as shows_module
from penguwatch.db import showquery as showquery_module
from penguwatch.db.repository import DatabaseRepository

pytestmark = pytest.mark.skipif(os.environ.get("PENGUWATCH_PERF") != "1", reason="timing run: PENGUWATCH_PERF=1")

TITLES, EPISODES = 5000, 20


async def _fill(repo):
    rng = random.Random(7)
    today = clock.today()
    async with repo.write() as db:
        for i in range(1, TITLES + 1):
            dated = rng.random() < 0.7  # 30% still have no release date (before the backfill reaches them)
            released = f"{rng.randint(1990, today.year + 1)}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}" if dated else None
            await db.execute(
                "INSERT INTO shows (id, title, status, priority, imdb_rating, simkl_rating, year, aired_episodes, "
                "total_episodes, released_on, media_type) VALUES (?, ?, 'plantowatch', ?, ?, ?, ?, ?, ?, ?, 'show')",
                (i, f"Title {i:05d}", rng.choice(["high", "medium", "low"]), round(rng.uniform(4, 10), 1),
                 round(rng.uniform(4, 10), 1), rng.choice([None, rng.randint(1990, today.year + 1)]),
                 rng.randint(0, EPISODES), EPISODES, released))
            await db.executemany(
                "INSERT INTO episodes (show_id, season, number, air_date) VALUES (?, 1, ?, ?)",
                [(i, n, f"{rng.randint(1990, today.year + 1)}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}")
                 for n in range(1, EPISODES + 1)])


async def _time(repo, sort_by, runs=5):
    out = []
    for _ in range(runs):
        await repo.set_state("perf", str(time.time()))  # a write drops the cached parse: the next read is cold
        t0 = time.perf_counter()
        await repo.get_shows(sort_by=sort_by)
        out.append((time.perf_counter() - t0) * 1000)
    warm = []
    for _ in range(runs):
        t0 = time.perf_counter()
        await repo.get_shows(sort_by=sort_by)
        warm.append((time.perf_counter() - t0) * 1000)
    return sorted(out)[len(out) // 2], sorted(warm)[len(warm) // 2]


@pytest.mark.asyncio
async def test_sort_timing_at_5000_titles(tmp_path, monkeypatch):
    repo = DatabaseRepository(str(tmp_path / "perf.db"))
    await repo.initialize([])
    try:
        await _fill(repo)
        await repo.get_shows()  # warm-up (imports, page cache)
        real, real_first = showquery_module.out_first_sql, shows_module.FIRST_EPISODE_SQL
        for sort_by in ("imdb", "priority", "title"):
            # before 0.18: no out term, no first-episode column in the parse
            monkeypatch.setattr(showquery_module, "out_first_sql", lambda today, alias="s", now=None: ("'x'", []))
            monkeypatch.setattr(shows_module, "FIRST_EPISODE_SQL", "NULL")
            before = await _time(repo, sort_by)
            monkeypatch.setattr(showquery_module, "out_first_sql", real)
            monkeypatch.setattr(shows_module, "FIRST_EPISODE_SQL", real_first)
            after = await _time(repo, sort_by)
            print(f"\n[perf] {TITLES} titles, {TITLES * EPISODES} episodes, sort_by={sort_by}: "
                  f"without the term cold/warm ms = {before[0]:.1f}/{before[1]:.1f}; "
                  f"with it cold/warm ms = {after[0]:.1f}/{after[1]:.1f}")
        # the plan of the sort query: the episode test is an index seek
        db = await repo.read_connection()
        sql, params = showquery_module.out_first_sql(clock.today())
        plan = await (await db.execute(f"EXPLAIN QUERY PLAN SELECT s.id FROM shows s ORDER BY {sql}, s.imdb_rating DESC", params)).fetchall()
        print("[perf] plan:", [r[3] for r in plan])
    finally:
        await repo.close()
