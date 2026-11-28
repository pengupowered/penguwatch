"""Episode codes ("S01E02"), as stored in `last_watched` / `next_to_watch` and shown on the pages."""

import re
from typing import Optional, Tuple


def format_episode_code(season: Optional[int], number: Optional[int]) -> Optional[str]:
    if season is None or number is None:
        return None
    return f"S{int(season):02d}E{int(number):02d}"


def parse_episode_code(code: Optional[str]) -> Optional[Tuple[int, int]]:
    """(season, number) from "S01E02"; "E12" (absolute numbering, common for anime) is season 1."""
    if not code:
        return None
    m = re.match(r"^\s*S(\d+)\s*E(\d+)", str(code), re.IGNORECASE)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.match(r"^\s*E(\d+)", str(code), re.IGNORECASE)
    if m:
        return 1, int(m.group(1))
    return None
