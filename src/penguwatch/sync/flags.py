"""The upkeep's small state blobs in app_state (JSON): which titles the calendar flagged for a new episode list, which
episode lists were refused as too large, and what the calendar showed last time for each title.

Plain functions on a repository, no engine needed. Every loader tolerates a missing or damaged value (it reads as
empty); every writer deletes the key when the blob becomes empty."""

import json
import time
from typing import Any, Dict, Optional

STATE_REFETCH = "episodes_refetch"      # ids of titles the calendar showed something new or moved for
STATE_CALENDAR_SEEN = "calendar_seen"   # {show id: what the calendar showed last time we asked for its list again}
STATE_CALENDAR_AT = "calendar_checked_at"
STATE_REFUSALS = "episodes_too_large"   # {show id: {at, limit_bytes}}


# The titles the calendar showed something new or moved for (a JSON list of show ids): their lists are fetched at the
# next pass whatever their age, and the flag goes when a list was fetched.
async def load_refetch(repository) -> set:
    try:
        data = json.loads(await repository.get_state(STATE_REFETCH) or "[]")
    except ValueError:
        return set()
    return {i for i in data if isinstance(i, int)} if isinstance(data, list) else set()


async def store_refetch(repository, ids: set) -> None:
    if ids:
        await repository.set_state(STATE_REFETCH, json.dumps(sorted(ids)))
    else:
        await repository.delete_state(STATE_REFETCH)


async def unflag_refetch(repository, show_id: int) -> None:
    flagged = await load_refetch(repository)
    if show_id in flagged:
        await store_refetch(repository, flagged - {show_id})


# Which titles' episode lists were refused as over the size limit, kept so the skip and the checklist note survive a
# restart (the System tab's list is in memory only).
async def load_refusals(repository) -> Dict[str, Dict[str, Any]]:
    try:
        data = json.loads(await repository.get_state(STATE_REFUSALS) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def refusal_of(repository, show_id: int) -> Optional[Dict[str, Any]]:
    record = (await load_refusals(repository)).get(str(show_id))
    return record if isinstance(record, dict) else None


async def set_refusal(repository, show_id: int, limit_bytes: Optional[int]) -> None:
    """Remembers (limit_bytes) or forgets (None) that this title's episode list was refused."""
    known = await load_refusals(repository)
    if limit_bytes is None:
        if known.pop(str(show_id), None) is None:
            return
    else:
        known[str(show_id)] = {"at": time.time(), "limit_bytes": limit_bytes}
    if known:
        await repository.set_state(STATE_REFUSALS, json.dumps(known))
    else:
        await repository.delete_state(STATE_REFUSALS)


async def load_calendar_seen(repository) -> Dict[str, str]:
    try:
        data = json.loads(await repository.get_state(STATE_CALENDAR_SEEN) or "{}")
    except ValueError:
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(data, dict) else {}


async def store_calendar_seen(repository, seen: Dict[str, str]) -> None:
    await repository.set_state(STATE_CALENDAR_SEEN, json.dumps(seen, sort_keys=True))
