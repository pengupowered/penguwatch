"""Up Next reads every title's next episode in one query (P8), with the same entries as one query per title gave."""

from datetime import datetime, timezone

import pytest

from penguwatch.models import Show, ShowStatus


async def _watching(repo, i, next_to_watch=None):
    sid = await repo.upsert_show(Show(ids={"simkl": 100 + i}, title=f"Show {i}", status=ShowStatus.WATCHING))
    await repo.upsert_episode_list(sid, [{"season": 1, "number": n, "title": f"Ep {i}.{n}", "air_date": f"2020-01-0{n}",
                                          "air_at": "2020-01-02T20:00:00Z" if n == 2 else None} for n in (1, 2, 3)])
    await repo.set_episodes_watched(sid, [(1, 1)], True)
    await repo.update_show_fields(sid, {"episodes_synced_at": datetime.now(timezone.utc).isoformat()})
    await repo.recompute_progress_from_episodes(sid)
    await repo.update_show_fields(sid, {"status": "watching"})
    if next_to_watch is not None:
        await repo.update_show_fields(sid, {"next_to_watch": next_to_watch})
    return sid


@pytest.mark.asyncio
async def test_next_episodes_come_from_one_query(repo):
    ids = [await _watching(repo, i) for i in range(12)]
    odd = await _watching(repo, 50, next_to_watch="E")  # not a code: shown as it is
    missing = await _watching(repo, 51, next_to_watch="s05e01")  # a code the list does not have
    db = await repo.read_connection()
    statements = []
    await db.set_trace_callback(statements.append)
    try:
        entries = {e["id"]: e for e in await repo.get_up_next()}
    finally:
        await db.set_trace_callback(None)
    episode_reads = [s for s in statements if "FROM episodes" in s and "fe.show_id" not in s]
    assert len(episode_reads) == 1, episode_reads
    for i, sid in enumerate(ids):
        assert entries[sid]["up_next"] == {"season": 1, "number": 2, "code": "S01E02", "title": f"Ep {i}.2",
                                           "air_date": "2020-01-02", "air_at": "2020-01-02T20:00:00Z"}
    assert entries[odd]["up_next"] == {"code": "E"}
    assert entries[missing]["up_next"] == {"season": 5, "number": 1, "code": "S05E01", "title": None,
                                           "air_date": None, "air_at": None}


@pytest.mark.asyncio
async def test_no_next_episode_reads_nothing(repo):
    sid = await repo.upsert_show(Show(ids={"simkl": 1}, title="Fresh", status=ShowStatus.WATCHING))
    entries = await repo.get_up_next()
    assert [e["up_next"] for e in entries if e["id"] == sid] == [None]
