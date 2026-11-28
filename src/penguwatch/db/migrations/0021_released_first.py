"""0021: when a title came out, and which source the IMDb column really holds.

- `shows.released_on` (TEXT, ISO date): the title's first release (a movie's release date, a series' first air date).
  NULL until a catalogue says (the next enrichment pass fills it); the "is it out" rule (penguwatch.release) falls
  back on episode dates and the year while it is NULL;
- `shows.imdb_rating_source` (TEXT): which source `imdb_rating` really holds, 'imdb', 'mal' or 'simkl' (the catalogue
  stands in MyAnimeList, then SIMKL's own score, for an anime without an IMDb score); NULL: not recorded (shown as IMDb);
- `shows.simkl_votes` (INTEGER): how many votes SIMKL's own rating has (kept, not shown yet);
- `idx_episodes_show_air` on episodes(show_id, air_date): "has this title an episode that aired by today" is one seek.

A second run changes nothing (each column is added only when missing).
"""

import aiosqlite

COLUMNS = ("released_on TEXT", "imdb_rating_source TEXT", "simkl_votes INTEGER")


async def migrate(conn: aiosqlite.Connection) -> None:
    cursor = await conn.execute("PRAGMA table_info(shows)")
    have = {row[1] for row in await cursor.fetchall()}
    for column in COLUMNS:
        if column.split()[0] not in have:
            await conn.execute(f"ALTER TABLE shows ADD COLUMN {column}")
    await conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_show_air ON episodes(show_id, air_date)")
