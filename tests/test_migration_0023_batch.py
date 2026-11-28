"""Migration 0023 writes the search text in one batch (P9): the same text, row for row, as one UPDATE per title."""

import importlib

import pytest

from penguwatch.db.repository import DatabaseRepository
from penguwatch.db.titles import search_text_for_row

migration = importlib.import_module("penguwatch.db.migrations.0023_search_initials")


async def _old_migrate(conn) -> None:
    """0023 as it was released (one UPDATE per title)."""
    cursor = await conn.execute("SELECT id, title, en_title, alt_titles_json, network, genres_json FROM shows")
    for show_id, *source in await cursor.fetchall():
        await conn.execute("UPDATE shows SET search_text = ? WHERE id = ?", (search_text_for_row(source), show_id))


ROWS = [
    ("Saturday Night Live", None, None, "NBC", '["Comedy"]'),
    ("Shingeki no Kyojin", "Attack on Titan", '["AoT", "進撃の巨人", "  "]', None, '["Anime", "Action"]'),
    ("Ça & là: l'été", None, "not json", "Canal+", "[1, null, \"Drama\"]"),
    ("100% Wolf", None, "[]", "", "[]"),
    ("M*A*S*H", "MASH", '["M.A.S.H."]', "CBS", None),
    ("", None, None, None, None),
]


@pytest.mark.asyncio
async def test_batched_0023_gives_the_same_text_as_the_released_one(tmp_path):
    repo = DatabaseRepository(str(tmp_path / "m.db"))
    await repo.initialize([])
    db = await repo.get_connection()
    for i, (title, en, alt, network, genres) in enumerate(ROWS):
        await db.execute("INSERT INTO shows (title, en_title, alt_titles_json, network, genres_json) VALUES (?, ?, ?, ?, ?)",
                         (title, en, alt, network, genres))
    await db.commit()

    async def texts():
        return [tuple(r) for r in await (await db.execute("SELECT id, search_text FROM shows ORDER BY id")).fetchall()]

    await db.execute("UPDATE shows SET search_text = NULL")
    await _old_migrate(db)
    old = await texts()
    await db.execute("UPDATE shows SET search_text = NULL")
    await migration.migrate(db)
    new = await texts()
    await db.commit()
    assert len(new) == len(ROWS) and all(t is not None for _, t in new)
    assert new == old
    await repo.close()


@pytest.mark.asyncio
async def test_0023_is_one_statement_for_the_whole_library(tmp_path):
    repo = DatabaseRepository(str(tmp_path / "m.db"))
    await repo.initialize([])
    db = await repo.get_connection()
    await db.executemany("INSERT INTO shows (title) VALUES (?)", [(f"T{i}",) for i in range(50)])
    await db.commit()
    calls = []
    original_execute = db.execute

    async def counting(sql, *a, **k):
        calls.append(sql)
        return await original_execute(sql, *a, **k)

    db.execute = counting
    try:
        await migration.migrate(db)
    finally:
        del db.execute
    await db.commit()
    assert [c for c in calls if c.startswith("UPDATE")] == []  # the updates go as one executemany
    await repo.close()
