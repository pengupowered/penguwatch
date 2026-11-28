"""0023: the search text of every title gains the initials of its names ("snl" finds "Saturday Night Live").

No schema change: shows.search_text is recomputed for every row (textsearch.build_search_text), in one batch of
updates. Running it again gives the same text."""

import aiosqlite

from penguwatch.db.titles import search_text_for_row


async def migrate(conn: aiosqlite.Connection) -> None:
    cursor = await conn.execute("SELECT id, title, en_title, alt_titles_json, network, genres_json FROM shows")
    await conn.executemany("UPDATE shows SET search_text = ? WHERE id = ?",
                           [(search_text_for_row(source), show_id) for show_id, *source in await cursor.fetchall()])
