"""The SIMKL driver's options: config.yaml's `simkl:` section. The sync options (the three intervals, "How aggressive" and
its four single numbers) are `SyncOptions`' (drivers/sync_options.py); this adds the login, `app_name` and the five
reply-size limits. The Settings tab shows them with these ranges and defaults (penguwatch.settings.registry); the login is
not a setting."""

from typing import ClassVar

from pydantic import Field, field_validator

from penguwatch.drivers.sync_options import SyncOptions


class SimklOptions(SyncOptions):
    section: ClassVar[str] = "simkl"

    client_id: str = ""
    access_token: str = ""
    # The name in the User-Agent of every request to SIMKL
    app_name: str = Field(default="PenguWatch", min_length=1, max_length=40)
    # The largest reply read from SIMKL, in MB after decompression, by kind of call. A reply needs about 8 times its
    # size in memory to be parsed. Over a limit the call fails (see docs/configuration.md)
    max_library_reply_mb: int = Field(default=128, ge=1, le=1024)
    max_ratings_reply_mb: int = Field(default=128, ge=1, le=1024)
    max_episode_list_reply_mb: int = Field(default=64, ge=1, le=1024)
    max_discovery_reply_mb: int = Field(default=32, ge=1, le=1024)
    max_other_reply_mb: int = Field(default=16, ge=1, le=1024)

    @field_validator("app_name")
    @classmethod
    def _printable(cls, value: str) -> str:
        value = value.strip()
        if not value or not value.isprintable() or not value.isascii():
            raise ValueError("simkl.app_name: 1 to 40 printable ASCII characters (it is sent in a request header)")
        return value
