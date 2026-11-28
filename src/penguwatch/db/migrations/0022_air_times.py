"""0022: the moment an episode airs, not only its day.

- `episodes.air_at` (TEXT, UTC instant such as `2026-11-26T15:26:00Z`): when the episode airs, NULL while only a date is
  known (`air_date` stays the household's date of that moment, or the plain date); the "has it aired" rule
  (penguwatch.release) compares the instant when there is one;
- `episodes.air_src` (TEXT): 'schedule' when the airing list set the time (a later episode-list fetch does not undo a
  time that list gave for an episode that has not aired), NULL otherwise;
- `shows.next_episode_air_at` (TEXT): the instant of the next episode that has not aired, next to `next_episode_air_date`;
- `idx_episodes_show_air_at` on episodes(show_id, air_at).

Nothing is guessed: the instants fill in as each episode list is fetched again. A second run changes nothing (each
column is added only when missing).
"""

import aiosqlite


async def _add(conn: aiosqlite.Connection, table: str, column: str) -> None:
    cursor = await conn.execute(f"PRAGMA table_info({table})")
    if column.split()[0] not in {row[1] for row in await cursor.fetchall()}:
        await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")


async def migrate(conn: aiosqlite.Connection) -> None:
    await _add(conn, "episodes", "air_at TEXT")
    await _add(conn, "episodes", "air_src TEXT")
    await _add(conn, "shows", "next_episode_air_at TEXT")
    await conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_show_air_at ON episodes(show_id, air_at)")
