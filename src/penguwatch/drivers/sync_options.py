"""The sync settings every library driver with an account has: how often to pull, when the app counts as idle, and how
aggressive the background upkeep is (penguwatch.pace). A driver's options model inherits `SyncOptions`, lists
`sync_settings(...)` among its Settings rows and gives its library class `SyncPacing`; the engine and the worker then
need to know nothing of the driver. The option names are the stored keys (`<driver>.sync_pace`, ...): they are
the same for every driver, so a driver's stored settings keep their names."""

from typing import Any, ClassVar, Optional, Tuple, Literal

from pydantic import BaseModel, Field, model_validator

from penguwatch.drivers.base import DriverSetting
from penguwatch.pace import NORMAL, Pace, pace_from_options

# library attribute <- the option of the driver's options (the options object is the one in the live config, which the
# settings manager has already updated when the applier runs)
SYNC_INTERVAL_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("pull_interval_minutes", "auto_sync_interval_minutes"),
    ("idle_pull_interval_minutes", "idle_sync_interval_minutes"),
    ("idle_after_hours", "idle_after_hours"))


class SyncOptions(BaseModel):
    """The sync part of a driver's config.yaml section."""

    section: ClassVar[str] = ""  # the driver's section name, for messages

    # How often to check the account for changes (cheap: one call unless something changed)
    auto_sync_interval_minutes: int = Field(default=30, ge=5, le=1440)
    # After this many hours without a user interaction, pull only every idle_sync_interval_minutes
    idle_after_hours: int = Field(default=12, ge=1, le=168)
    idle_sync_interval_minutes: int = Field(default=180, ge=15, le=1440)
    # How aggressive the background upkeep is (penguwatch.pace): the preset, then four single numbers that win over
    # it when set (empty: the preset's)
    sync_pace: Literal["gentle", "normal", "fast"] = "normal"
    call_pause_seconds: Optional[float] = Field(default=None, ge=0.05, le=10)
    details_per_pass: Optional[int] = Field(default=None, ge=1, le=500)
    episode_lists_per_pass: Optional[int] = Field(default=None, ge=1, le=500)
    refresh_age_percent: Optional[int] = Field(default=None, ge=10, le=1000)

    @model_validator(mode="after")
    def _idle_not_more_often(self):
        if self.idle_sync_interval_minutes < self.auto_sync_interval_minutes:
            prefix = f"{self.section}." if self.section else ""
            raise ValueError(f"{prefix}idle_sync_interval_minutes must not be below auto_sync_interval_minutes")
        return self


class SyncPacing:
    """For a library class: the pull intervals the worker reads (kept current by `apply_sync_options`) and the pace
    the engine reads. `sync_options` is the driver's live options object (None: the defaults, Normal pace)."""

    pull_interval_minutes = 30
    idle_pull_interval_minutes = 180
    idle_after_hours = 12
    sync_options: Any = None

    @property
    def pace(self) -> Pace:
        """How aggressive the upkeep is, read from the live options on every use."""
        return pace_from_options(self.sync_options) if self.sync_options is not None else NORMAL

    def apply_sync_options(self, options: Any) -> None:
        for attribute, option in SYNC_INTERVAL_FIELDS:
            setattr(self, attribute, getattr(options, option))


def sync_settings(account: str, pause_note: str = "") -> Tuple[Tuple[DriverSetting, ...], Tuple[DriverSetting, ...]]:
    """The Settings rows of `SyncOptions`: (those under Sync, those under Advanced). `account` names the service in
    the text; `pause_note` is an extra sentence about the service's request limits."""
    pause = ("The pause between two per-title requests of one round (details, episode lists). Empty: the "
             "pause of the How aggressive choice (Gentle 1 s, Normal 0.5 s, Fast 0.2 s)."
             + (f" {pause_note}" if pause_note else ""))
    sync = (
        DriverSetting("auto_sync_interval_minutes", "sync", "Check for changes every",
                      f"How often PenguWatch asks your {account} account for changes while the app is in use.",
                      unit="min"),
        DriverSetting("idle_after_hours", "sync", "Quiet after",
                      "With nobody using the app for this long, PenguWatch checks less often.", unit="h"),
        DriverSetting("idle_sync_interval_minutes", "sync", "Check while quiet every",
                      "How often the account is checked after a quiet spell. Not below the check above.", unit="min"),
        DriverSetting("sync_pace", "sync", "How aggressive",
                      "How hard PenguWatch works to keep details and episode lists up to date. Gentle: a 1 s pause "
                      "between requests, 10 titles per round, and details and episode lists may get twice as old. "
                      "Normal (what PenguWatch always did): a 0.5 s pause, 25 titles per round, ages as listed on the "
                      "Sync page. Fast: a 0.2 s pause, 60 titles per round, details and lists refreshed at half the "
                      "age (about twice as many requests a day). Checking your account for changes is not affected: "
                      "that is the three intervals above. Requests are always made one at a time.",
                      choice_labels={"gentle": "Gentle", "normal": "Normal", "fast": "Fast"}),
    )
    advanced = (
        DriverSetting("call_pause_seconds", "advanced", "Pause between requests", pause, unit="s",
                      empty="from How aggressive"),
        DriverSetting("details_per_pass", "advanced", "Titles' details per round",
                      "How many titles get their details (ratings, network, sequels) fetched in one round. Empty: "
                      "Gentle 10, Normal 25, Fast 60.", unit="titles", empty="from How aggressive"),
        DriverSetting("episode_lists_per_pass", "advanced", "Episode lists per round",
                      "How many titles get their episode list fetched in one round. Empty: Gentle 10, Normal 25, "
                      "Fast 60.", unit="titles", empty="from How aggressive"),
        DriverSetting("refresh_age_percent", "advanced", "How old data may get",
                      "How old, in per cent of the usual age, stored details and episode lists may get before they "
                      "are fetched again: 100 is the usual (details 14 days, episode lists of what you watch 20 hours "
                      "to 3 days), 200 twice as old, 50 half. Empty: Gentle 200, Normal 100, Fast 50.", unit="%",
                      empty="from How aggressive"),
    )
    return sync, advanced
