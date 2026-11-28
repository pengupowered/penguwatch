"""display.phone_tabs: which tabs the phone's bottom bar shows, and in which order."""

import logging
import re

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from penguwatch.config import PHONE_TABS_DEFAULT, DisplayConfig
from penguwatch.main import app
from penguwatch.settings import schema


def test_the_default_is_the_bar_it_was_before_it_was_a_setting():
    assert DisplayConfig().phone_tabs == ["upnext", "optimizer", "library"] == list(PHONE_TABS_DEFAULT)


def test_a_valid_list_is_kept_in_order():
    assert DisplayConfig(phone_tabs=["schedule", "upnext"]).phone_tabs == ["schedule", "upnext"]
    assert DisplayConfig(phone_tabs="library").phone_tabs == ["library"]


def test_unknown_routes_are_dropped_with_a_log_line(caplog):
    with caplog.at_level(logging.WARNING, logger="penguwatch.config"):
        got = DisplayConfig(phone_tabs=["upnext", "gone", "library"]).phone_tabs
    assert got == ["upnext", "library"]
    assert "'gone'" in caplog.text


@pytest.mark.parametrize("bad", [[], ["nope"], ["upnext", "upnext"], ["upnext", "optimizer", "library", "schedule", "pick"],
                                 [1], {"a": 1}])
def test_a_refused_list(bad):
    with pytest.raises(ValidationError):
        DisplayConfig(phone_tabs=bad)


def test_four_are_allowed():
    assert len(DisplayConfig(phone_tabs=["upnext", "optimizer", "library", "schedule"]).phone_tabs) == 4


def test_the_schema_offers_every_tab_with_its_title():
    spec = next(s for s in schema.build_schema()["settings"] if s["key"] == "display.phone_tabs")
    assert spec["type"] == "tabs" and (spec["min_length"], spec["max_length"]) == (1, 4)
    assert "upnext" in spec["choices"] and spec["choice_labels"]["optimizer"] == "Optimizer"
    assert spec["default"] == ["upnext", "optimizer", "library"]


@pytest.mark.asyncio
async def test_the_page_puts_the_bar_in_the_settings_order():
    class _C:
        pass
    from penguwatch.config import HouseholdConfig
    c = _C()
    c.config = _C()
    c.config.household = HouseholdConfig()
    c.config.display = DisplayConfig(phone_tabs=["library", "upnext", "schedule"])
    app.state.container = c
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            html = (await ac.get("/")).text
    finally:
        del app.state.container
    assert re.findall(r'data-tab="(\w+)-tab"[^>]*data-bar="(\d)"', html) == [("upnext", "2"), ("watchlist", "1"), ("calendar", "3")]
