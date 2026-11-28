"""0024: an anime's unlabelled stand-in in the IMDb column is looked at again by the next enrichment pass.

Before 0021 an anime without an IMDb score kept MyAnimeList's or SIMKL's score in `imdb_rating` with no name for it, and
the enrichment that followed left it alone unless it still matched MAL's score. Such a value (an anime, a score, no source
recorded, no votes: a real IMDb score always came with its votes) is marked as never enriched (`enriched_at` emptied), so the pass that fetches
details (stale titles first) names its source, or replaces it with the current stand-in, or clears it
(neutral.titles.ratings_columns). Which of MAL and SIMKL a stored number came from cannot be told from the database, so nothing is
labelled here. A second run changes nothing (those rows are already empty)."""

import aiosqlite


async def migrate(conn: aiosqlite.Connection) -> None:
    await conn.execute(
        "UPDATE shows SET enriched_at = NULL WHERE media_type = 'anime' AND imdb_rating IS NOT NULL "
        "AND imdb_rating_source IS NULL AND imdb_votes IS NULL AND enriched_at IS NOT NULL")
