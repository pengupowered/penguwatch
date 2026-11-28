"""The generic sync options (drivers/sync_options.py): what a second account driver gets by inheriting them."""

from types import SimpleNamespace

import pytest

from penguwatch.drivers.simkl import SimklDriver
from penguwatch.drivers.simkl.options import SimklOptions
from penguwatch.drivers.sync_options import SyncOptions, SyncPacing, sync_settings
from penguwatch.pace import NORMAL, PRESETS

FIELDS = ["auto_sync_interval_minutes", "idle_after_hours", "idle_sync_interval_minutes", "sync_pace",
          "call_pause_seconds", "details_per_pass", "episode_lists_per_pass", "refresh_age_percent"]


class OtherOptions(SyncOptions):
    section = "other"
    token: str = ""


class OtherLibrary(SyncPacing):
    def __init__(self, options):
        self.sync_options = options
        self.apply_sync_options(options)


def test_a_driver_inheriting_the_options_has_every_sync_field_with_the_same_defaults_and_limits():
    assert all(f in OtherOptions.model_fields and f in SimklOptions.model_fields for f in FIELDS)
    assert {f: OtherOptions.model_fields[f].default for f in FIELDS} == {f: SimklOptions.model_fields[f].default
                                                                         for f in FIELDS}
    with pytest.raises(ValueError, match="other.idle_sync_interval_minutes must not be below"):
        OtherOptions(auto_sync_interval_minutes=60, idle_sync_interval_minutes=30)
    with pytest.raises(ValueError, match="simkl.idle_sync_interval_minutes must not be below"):
        SimklOptions(auto_sync_interval_minutes=60, idle_sync_interval_minutes=30)


def test_the_settings_rows_cover_the_sync_fields_and_the_simkl_driver_lists_them_in_page_order():
    sync, advanced = sync_settings("Other", pause_note="Other has no limit.")
    assert [r.field for r in sync + advanced] == [FIELDS[i] for i in (0, 1, 2, 3, 4, 5, 6, 7)]
    assert "your Other account" in sync[0].effect and advanced[0].effect.endswith("Other has no limit.")
    assert [r.field for r in SimklDriver.settings if r.field in FIELDS] == [r.field for r in sync + advanced]


def test_a_library_takes_its_intervals_and_reads_its_pace_from_the_live_options():
    options = OtherOptions(sync_pace="fast", auto_sync_interval_minutes=10, idle_sync_interval_minutes=200,
                           idle_after_hours=7)
    library = OtherLibrary(options)
    assert (library.pull_interval_minutes, library.idle_pull_interval_minutes, library.idle_after_hours) == (10, 200, 7)
    assert library.pace is PRESETS["fast"]
    options.sync_pace = "gentle"  # what the Settings page does
    options.details_per_pass = 3
    assert library.pace.name == "gentle" and library.pace.details_per_pass == 3


def test_a_library_without_options_has_the_defaults_and_the_normal_pace():
    library = SyncPacing()
    assert library.pace is NORMAL
    assert (library.pull_interval_minutes, library.idle_pull_interval_minutes, library.idle_after_hours) == (30, 180, 12)
    library.apply_sync_options(SimpleNamespace(auto_sync_interval_minutes=5, idle_sync_interval_minutes=15,
                                               idle_after_hours=1))
    assert library.pull_interval_minutes == 5
