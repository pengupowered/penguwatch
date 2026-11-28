"""Single source of "now" and "today" for the household.

Stored timestamps stay UTC ISO strings (``utc_now()``); only day-level
decisions (renewal countdowns, air dates, weekday charts, notification hour)
use the configured zone via ``now()`` / ``today()``.
"""

import logging
import os
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_zone: tzinfo = timezone.utc


def _resolve(zone_name: Optional[str]) -> tzinfo:
    name = (zone_name or "").strip() or os.environ.get("TZ", "").strip()
    if not name or name.upper() == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(name)
    except Exception:  # unknown name, malformed key or missing tzdata
        logger.warning("Unknown time zone %r; falling back to UTC.", name)
        return timezone.utc


def configure(zone_name: Optional[str]) -> None:
    """Set the household zone (IANA name). Empty uses the TZ env var, else UTC."""
    global _zone
    _zone = _resolve(zone_name)


def tz() -> tzinfo:
    return _zone


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def now() -> datetime:
    return utc_now().astimezone(_zone)


def today() -> date:
    return now().date()


def iso(dt: datetime) -> str:
    """The stored form of an instant: an ISO 8601 string."""
    return dt.isoformat()


def older_than(ts: Optional[str], delta: timedelta, now: Optional[datetime] = None) -> bool:
    """True when `ts` (ISO) is missing, unreadable or older than `delta` (against `utc_now()`, the clock the
    *_synced_at / *_at stamps are written with, unless `now` is given)."""
    if not ts:
        return True
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (now or utc_now()) - dt > delta
    except ValueError:
        return True
