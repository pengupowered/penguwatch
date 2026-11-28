"""Values the page asks for at every load are computed once until a write changes what they read: the optimizer plan
and tidy (P4), the rating sources' counts and the dashboard stats (P5), the ratings import's title index (P7)."""

from datetime import datetime, timedelta, timezone

import pytest

from penguwatch import clock
from penguwatch.api.upnext import get_tidy
from penguwatch.config import OptimizerConfig
from penguwatch.models import ServiceConfig, Show, ShowStatus
from penguwatch.optimizer.engine import SubscriptionOptimizer
from penguwatch.ratings import RatingMatch, RatingSourceSpec, RatingValue


@pytest.fixture
async def repo(make_repo):
    r = await make_repo("derived.db", [ServiceConfig(id="svc", name="Svc", monthly_cost=5.0, is_active=True),
                                       ServiceConfig(id="other", name="Other", monthly_cost=7.0, is_active=False)])
    await r.create_rating_source(RatingSourceSpec(id="critics", name="Critics", label="CR", scale_min=0, scale_max=100,
                                                  decimals=0))
    for i, (title, status) in enumerate([("Alpha", ShowStatus.WATCHING), ("Beta", ShowStatus.PLANTOWATCH),
                                         ("Gamma", ShowStatus.WATCHING)]):
        await r.upsert_show(Show(ids={"simkl": i + 1}, title=title, year=2020, status=status, service_id="other",
                                 imdb_rating=7.0 + i, aired_episodes=5))
    return r


async def _statements(repo, call):
    """The SQL statements `call()` runs on the read connection, and its result."""
    db = await repo.read_connection()
    seen = []
    await db.set_trace_callback(seen.append)
    try:
        result = await call()
    finally:
        await db.set_trace_callback(None)
    return seen, result


@pytest.mark.asyncio
async def test_rating_sources_are_counted_once_until_a_write(repo):
    first = await repo.get_rating_sources()
    seen, again = await _statements(repo, repo.get_rating_sources)
    assert seen == [] and again == first
    again[0].rated_titles = 999  # a caller's copy
    assert (await repo.get_rating_sources())[0].rated_titles != 999
    show_id = (await repo.get_shows())[0].id
    await repo.set_title_ratings("critics", {show_id: RatingValue(value=50)})
    assert next(s for s in await repo.get_rating_sources() if s.id == "critics").rated_titles == 1


@pytest.mark.asyncio
async def test_dashboard_stats_are_kept_until_a_write_or_the_next_minute(repo, monkeypatch):
    first = await repo.get_dashboard_stats()
    seen, again = await _statements(repo, repo.get_dashboard_stats)
    assert seen == [] and again == first
    again["total_shows"] = -1  # a caller's copy (the stats route adds to it)
    assert (await repo.get_dashboard_stats())["total_shows"] == 3
    await repo.upsert_show(Show(ids={"simkl": 9}, title="Delta", status=ShowStatus.WATCHING))
    assert (await repo.get_dashboard_stats())["total_shows"] == 4
    later = clock.utc_now() + timedelta(minutes=1)
    monkeypatch.setattr(clock, "utc_now", lambda: later)
    seen, _ = await _statements(repo, repo.get_dashboard_stats)
    assert seen  # the 30-day count moves with the clock: built again


@pytest.mark.asyncio
async def test_the_title_index_survives_imports_and_follows_title_changes(repo, monkeypatch):
    builds = []
    original = repo._build_title_index

    async def counted():
        builds.append(1)
        return await original()

    monkeypatch.setattr(repo, "_build_title_index", counted)
    index = await repo.title_index()
    alpha = index.find(RatingMatch(title="Alpha", year=2020))[0]["id"]
    await repo.set_title_ratings("critics", {alpha: RatingValue(value=10)}, events="summary")  # what an import writes
    await repo.set_state("unrelated", "x")
    assert await repo.title_index() is index and len(builds) == 1
    await repo.update_show_fields(alpha, {"ids": {"imdb": "tt7"}})  # a title's ids: built again
    assert [r["id"] for r in (await repo.title_index()).find(RatingMatch(imdb="tt7"))] == [alpha]
    await repo.upsert_show(Show(ids={"simkl": 8}, title="Epsilon", year=2021))
    assert (await repo.title_index()).find(RatingMatch(title="Epsilon"))
    assert len(builds) == 3


@pytest.mark.asyncio
async def test_the_optimizer_plan_is_kept_per_settings_until_a_write(repo, monkeypatch):
    optimizer = SubscriptionOptimizer(repository=repo, config=OptimizerConfig())
    first = await optimizer.calculate_plan()
    reads = []
    original = repo.get_shows
    monkeypatch.setattr(repo, "get_shows", lambda *a, **k: reads.append(1) or original(*a, **k))
    again = await optimizer.calculate_plan()
    assert reads == [] and again == first and again is not first
    again.service_rankings.clear()  # a caller's copy
    assert (await optimizer.calculate_plan()).service_rankings
    optimizer.config.max_active_services = 1  # settings change in place
    assert (await optimizer.calculate_plan()).max_active_services == 1 and len(reads) == 1
    await repo.set_service_active("other", True)
    plan = await optimizer.calculate_plan()
    assert len(reads) == 2 and plan.current_monthly_spend == first.current_monthly_spend + 7.0


@pytest.mark.asyncio
async def test_tidy_is_kept_until_a_write_or_the_next_minute(repo, monkeypatch):
    gamma = next(s for s in await repo.get_shows() if s.title == "Gamma")
    old = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    await repo.update_show_fields(gamma.id, {"last_watched_at": old, "watched_episodes": 2})
    first = await get_tidy(months=6, repo=repo)
    assert "Gamma" in [r["show"]["title"] for r in first["stale"]]
    seen, again = await _statements(repo, lambda: get_tidy(months=6, repo=repo))
    assert seen == [] and again == first
    again["stale"].clear()  # a caller's copy
    assert (await get_tidy(months=6, repo=repo))["stale"]
    # a dismissal is a write: it shows at once
    await repo.set_state("tidy_dismissed_stale", '{"%d": "2999-01-01T00:00:00+00:00"}' % gamma.id)
    assert "Gamma" not in [r["show"]["title"] for r in (await get_tidy(months=6, repo=repo))["stale"]]
    later = clock.utc_now() + timedelta(minutes=1)
    monkeypatch.setattr(clock, "utc_now", lambda: later)
    seen, _ = await _statements(repo, lambda: get_tidy(months=6, repo=repo))
    assert seen  # idle times move with the clock: built again


@pytest.mark.asyncio
async def test_a_derived_value_on_title_tables_ignores_other_writes(repo):
    calls = []

    async def build():
        calls.append(1)
        return len(calls)

    assert await repo.derived("k", build, depends=("episodes",)) == 1
    await repo.set_state("x", "1")
    await repo.update_show_fields((await repo.get_shows())[0].id, {"notes": "n"})  # shows only
    assert await repo.derived("k", build, depends=("episodes",)) == 1
    await repo.upsert_episode_list((await repo.get_shows())[0].id, [{"season": 1, "number": 1}])
    assert await repo.derived("k", build, depends=("episodes",)) == 2
    with pytest.raises(RuntimeError):
        async with repo.write():
            raise RuntimeError()
    assert await repo.derived("k", build, depends=("episodes",)) == 3  # unknown: everything counts as changed
