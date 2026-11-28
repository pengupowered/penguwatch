"""GET /api/shows paging (limit/offset, X-Total-Count), ready_to_binge, and GET /api/shows/counts."""

import pytest
from httpx import ASGITransport, AsyncClient

from penguwatch.main import app
from penguwatch.models import Show, ShowStatus
from tests.test_api import setup_test_app  # noqa: F401  (fixture)


async def _seed(repo):
    for i in range(7):
        await repo.upsert_show(Show(title=f"T{i}", status=ShowStatus.COMPLETED if i < 5 else ShowStatus.WATCHING,
                                    imdb_rating=9 - i / 10, aired_episodes=3, total_episodes=3))
    await repo.upsert_show(Show(title="Future", status=ShowStatus.PLANTOWATCH, released_on="2999-01-01"))


@pytest.mark.asyncio
async def test_paging_slices_the_same_order_and_reports_the_total(setup_test_app):
    await _seed(setup_test_app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        whole = await ac.get("/api/shows?view=card&sort_by=title")
        assert "x-total-count" not in whole.headers          # no paging parameters: unchanged
        ids = [s["id"] for s in whole.json()]
        got, total = [], None
        for off in range(0, len(ids), 3):
            r = await ac.get(f"/api/shows?view=card&sort_by=title&limit=3&offset={off}")
            total = int(r.headers["x-total-count"])
            got += [s["id"] for s in r.json()]
        assert got == ids and total == len(ids)
        full = await ac.get("/api/shows?sort_by=title&limit=2")   # the full shape pages too
        assert len(full.json()) == 2 and full.headers["x-total-count"] == str(len(ids))
        assert (await ac.get("/api/shows?limit=0")).status_code == 422
        assert (await ac.get("/api/shows?offset=-1")).status_code == 422


@pytest.mark.asyncio
async def test_ready_to_binge_filter_and_counts_match_the_list(setup_test_app):
    await _seed(setup_test_app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        every = (await ac.get("/api/shows?view=card")).json()
        ready = (await ac.get("/api/shows?view=card&ready_to_binge=true")).json()
        assert [s["id"] for s in ready] == [s["id"] for s in every if s["is_ready_to_binge"]]
        counts = (await ac.get("/api/shows/counts")).json()
        want = {}
        for s in every:
            c = want.setdefault(s["status"], {"total": 0, "hidden": 0})
            c["total"] += 1
            c["hidden"] += 0 if s["is_released"] else 1
        assert counts == want and counts["plantowatch"]["hidden"] == 1
        one = (await ac.get("/api/shows/counts?search=T1")).json()
        assert list(one) == ["completed"] and one["completed"]["total"] == 1
