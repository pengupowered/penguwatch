"""The SIMKL driver (https://simkl.com): a tracker with an account. It offers every capability: the catalogue
(search, details, episode lists, sequels), the account's library (device-PIN login with token renewal, a delta pull
along SIMKL's /sync/activities, pushes), the airing schedule, trending lists and recommendations, and the SIMKL and
IMDb (MyAnimeList for anime) ratings.

This module stays light (the registry imports it): `build` imports the parts that talk to SIMKL."""

import dataclasses
from typing import Any, ClassVar, Dict, FrozenSet, Mapping, Tuple

from penguwatch.drivers.base import BuiltinRatingSource, Capability, DriverSetting
from penguwatch.drivers.simkl.options import SimklOptions
from penguwatch.drivers.sync_options import sync_settings


MEMORY_NOTE = (" A reply needs about 8 times its size in memory and the container is capped at 1.5 GB by default, so a "
               "limit above about 150 MB needs a bigger memory cap.")


_SYNC_ROWS, _PACE_ROWS = sync_settings(
    "SIMKL", pause_note="SIMKL publishes no limit; very short pauses risk being refused.")


def _sized(row: DriverSetting) -> DriverSetting:
    """A size-limit row says what the limit costs in memory (the page allows up to 1024 MB; the container may not)."""
    return dataclasses.replace(row, effect=row.effect.replace(" A reply needs about 8 times its size in memory to read.", "")
                               .replace(" A reply needs about 8 times its size in memory", "") + MEMORY_NOTE) \
        if row.unit == "MB" else row


class SimklDriver:
    name: ClassVar[str] = "simkl"
    label: ClassVar[str] = "SIMKL"
    offers: ClassVar[FrozenSet[Capability]] = frozenset(Capability)
    options_model: ClassVar[type] = SimklOptions
    # (env var, option) the environment overrides
    env_options: ClassVar[Tuple[Tuple[str, str], ...]] = (("SIMKL_CLIENT_ID", "client_id"),
                                                           ("SIMKL_ACCESS_TOKEN", "access_token"))
    rating_sources: ClassVar[Tuple[BuiltinRatingSource, ...]] = (
        BuiltinRatingSource(id="simkl", name="SIMKL", label="SIMKL", column="simkl_rating",
                            votes_column="simkl_votes"),
        BuiltinRatingSource(id="imdb", name="IMDb (MyAnimeList for anime)", label="IMDb", column="imdb_rating",
                            votes_column="imdb_votes"),
    )
    secret_state_keys: ClassVar[Tuple[str, ...]] = ("access_token", "refresh_token", "client_id")
    key_provider: ClassVar[str] = "simkl"
    remote: ClassVar[bool] = True
    connect_kind: ClassVar[str] = "device_code"
    extras: ClassVar[Tuple[str, ...]] = ("credentials", "diagnose")  # an app id form, a connection check
    # a title's page on SIMKL, by media type
    title_urls: ClassVar[Dict[str, str]] = {"show": "https://simkl.com/tv/{id}", "anime": "https://simkl.com/anime/{id}",
                                            "movie": "https://simkl.com/movies/{id}"}
    takes_links: ClassVar[bool] = True  # Add title takes a pasted link to a title on SIMKL (SimklCatalog.parse_link)
    home_url: ClassVar[str] = "https://simkl.com"  # credited on the Services & Sync tab
    health_url: ClassVar[str] = "https://api.simkl.com/"  # what `penguwatch doctor` checks is reachable
    # The Settings tab (group "SIMKL"): the intervals under Sync, the User-Agent name under Advanced
    settings: ClassVar[Tuple[DriverSetting, ...]] = tuple(_sized(row) for row in (
        *_SYNC_ROWS,
        DriverSetting("app_name", "advanced", "App name sent to SIMKL",
                      "The name in the User-Agent of every request to SIMKL.", live=False),
        *_PACE_ROWS,
        DriverSetting("max_library_reply_mb", "advanced", "Largest library list reply",
                      "The most SIMKL's list of your titles (one kind, or one status of a kind) may be, after "
                      "decompression. A reply needs about 8 times its size in memory to read. Over it, PenguWatch asks "
                      "one status at a time; if one is still too large, that kind is not synced and the library is left "
                      "as it was.", unit="MB"),
        DriverSetting("max_ratings_reply_mb", "advanced", "Largest ratings list reply",
                      "The most SIMKL's list of your ratings may be, after decompression. A reply needs about 8 times "
                      "its size in memory to read. Over it, ratings are not pulled.", unit="MB"),
        DriverSetting("max_episode_list_reply_mb", "advanced", "Largest episode list reply",
                      "The most one title's SIMKL episode list may be, after decompression. A reply needs about 8 "
                      "times its size in memory to read. Over it, the stored list is kept.", unit="MB"),
        DriverSetting("max_discovery_reply_mb", "advanced", "Largest discovery reply",
                      "The most a SIMKL trending, calendar, airing, search or id-lookup reply may be, after "
                      "decompression. A reply needs about 8 times its size in memory to read. Over it, that list is "
                      "empty this time.", unit="MB"),
        DriverSetting("max_other_reply_mb", "advanced", "Largest other reply",
                      "The most any other SIMKL reply (a title's details, your account, what changed, a login, a "
                      "change you sent) may be, after decompression. A reply needs about 8 times its size in memory "
                      "to read.", unit="MB"),
    ))
    not_on_page: ClassVar[Mapping[str, str]] = {
        "client_id": "a credential: the stored login (Services & Sync) wins; the import moves a file value there",
        "access_token": "a credential: the stored login (Services & Sync) wins; the import moves a file value there",
    }
    # 0.15 / 80aebed defaults (frozen; its packaged example wrote the same values)
    legacy_defaults: ClassVar[Mapping[str, Any]] = {
        "auto_sync_interval_minutes": 30, "idle_after_hours": 12, "idle_sync_interval_minutes": 180,
        "app_name": "PenguWatch", "sync_pace": "normal", "call_pause_seconds": None, "details_per_pass": None,
        "episode_lists_per_pass": None, "refresh_age_percent": None, "max_library_reply_mb": 128, "max_ratings_reply_mb": 128,
        "max_episode_list_reply_mb": 64, "max_discovery_reply_mb": 32, "max_other_reply_mb": 16,
    }

    @classmethod
    async def build(cls, repository, options, *, app_version: str, on_request=None):
        """The running driver: the client with the stored login, and its capability objects."""
        from penguwatch.drivers.simkl.service import SimklService
        return await SimklService.create(repository, options, app_version=app_version, on_request=on_request)
