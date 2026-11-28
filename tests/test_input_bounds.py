"""S10/S17: unbounded inputs answer 422 (never a 500 or a stall), and the settings import parses off the event loop."""

import threading

import pytest
from httpx import ASGITransport, AsyncClient

from penguwatch.main import app
from penguwatch.security import reset_rate_limits
from tests.test_api import setup_test_app  # noqa: F401  (fixture)
from tests.settings_helpers import attach_manager


def client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture(autouse=True)
def clean():
    reset_rate_limits()


async def test_the_library_search_and_its_lists_are_bounded(setup_test_app):
    async with client() as ac:
        assert (await ac.get("/api/shows", params={"search": "a" * 200})).status_code == 200
        assert (await ac.get("/api/shows", params={"search": "a" * 201})).status_code == 422
        too_many = "&".join(["min_rating=imdb:5"] * 21)
        assert (await ac.get(f"/api/shows?{too_many}")).status_code == 422
        assert (await ac.get("/api/shows", params={"min_rating": "imdb:" + "9" * 100})).status_code == 422
        assert (await ac.get("/api/shows?min_rating=imdb:5&min_rating=imdb:6")).status_code == 200
        assert (await ac.get("/api/shows?" + "&".join(["member=person1"] * 51))).status_code == 422


async def test_the_catalogue_query_is_bounded(setup_test_app):
    async with client() as ac:
        assert (await ac.get("/api/catalog/search", params={"q": "a" * 1001})).status_code == 422
        # a pasted share link with its tracking parameters is longer than 200 characters: not refused for its length
        link = "https://www.themoviedb.org/tv/1667-snl?utm_source=share&utm_medium=app&" + "x=" + "a" * 600
        assert (await ac.get("/api/catalog/search", params={"q": link})).status_code != 422


@pytest.mark.parametrize("path", ["/api/calendar/upcoming", "/api/calendar.ics"])
async def test_days_ahead_is_bounded(setup_test_app, path):
    async with client() as ac:
        for bad in ("1000000000", "-1", "100001", "x"):
            assert (await ac.get(path, params={"days_ahead": bad})).status_code == 422, bad
        assert (await ac.get(path, params={"days_ahead": "30"})).status_code == 200


def test_pasted_links_with_absurd_numbers_are_not_ids():
    from penguwatch.drivers.simkl.service import SimklCatalog
    from penguwatch.library import parse_title_ref
    huge = "9" * 5000  # 4,300+ digits overflow int()
    assert parse_title_ref(f"https://www.themoviedb.org/tv/{huge}") is None
    assert parse_title_ref("tt" + "1" * 5000) is None
    assert parse_title_ref(f"https://www.imdb.com/title/tt{'1' * 30}/") is None
    assert SimklCatalog.parse_link(f"https://simkl.com/tv/{huge}/x") is None
    assert parse_title_ref("https://www.themoviedb.org/tv/1667-snl") == ("tmdb", 1667, "show")
    assert parse_title_ref("tt0072562")[:2] == ("imdb", "tt0072562")


async def test_the_settings_import_parses_off_the_event_loop(setup_test_app, tmp_path, monkeypatch):
    from penguwatch.settings.manager import SettingsManager
    await attach_manager(app.state.container, tmp_path, {})
    seen = {}
    original = SettingsManager.import_yaml

    def spy(self, text):
        seen["thread"] = threading.get_ident()
        return original(self, text)

    monkeypatch.setattr(SettingsManager, "import_yaml", spy)
    async with client() as ac:
        res = await ac.post("/api/settings/import", content="notify: {hour: 7}\n", headers={"Content-Type": "text/yaml"})
    assert res.status_code == 200, res.text
    assert seen["thread"] != threading.get_ident()


async def test_a_simkl_id_that_is_not_a_number_is_refused_at_the_edge(setup_test_app):
    """S13: it would become part of a SIMKL URL path (`1/../../users/settings` reached another endpoint). The edge is
    provider-neutral (a text id is letters, digits, _ and - only); the SIMKL driver then makes its own id an int."""
    bad = "1/../../users/settings?x="
    async with client() as ac:
        res = await ac.post("/api/shows", json={"title": "X", "ids": {"simkl": bad}})
        assert res.status_code == 422, res.text
        res = await ac.post("/api/discover/add", json={"title": "X", "ids": {"simkl": bad}})
        assert res.status_code == 422, res.text
        res = await ac.post("/api/tidy/apply", json={"status": "plantowatch", "sequels": [{"ids": {"simkl": bad}}]})
        assert res.status_code == 422, res.text
        res = await ac.post("/api/shows", json={"title": "X", "ids": {"imdb": "tt1\n/../x"}})
        assert res.status_code == 422, res.text
        ok = await ac.post("/api/shows", json={"title": "X", "ids": {"simkl": "12345", "imdb": "tt0000001"}})
        assert ok.status_code in (200, 201), ok.text


async def test_the_simkl_client_puts_only_a_number_in_a_details_path():
    import httpx
    from penguwatch.drivers.simkl.client import SimklClient, SimklError
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={})

    client_ = SimklClient("app-id", access_token="user-token")
    client_._http = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)
    for call in (client_.get_details, client_.get_episodes):
        with pytest.raises(SimklError):
            await call("tv", "1/../../users/settings?x=")
    assert seen == []  # nothing was sent
    await client_.get_details("tv", "123")
    assert seen and "/tv/123?" in seen[0]


def test_posters_and_banners_are_kept_only_on_the_hosts_the_drivers_use():
    """S12: the browser fetches these, so a hostile upstream could learn who looks and when."""
    from penguwatch.drivers.simkl.client import fanart_url, poster_url
    from penguwatch.drivers.tvmaze import mapper
    assert poster_url("1234/abcd") == "https://simkl.in/posters/1234/abcd_m.jpg"
    assert poster_url("https://simkl.in/posters/12/ab_m.jpg") == "https://simkl.in/posters/12/ab_m.jpg"
    assert fanart_url("https://wsrv.simkl.in/x.jpg") == "https://wsrv.simkl.in/x.jpg"
    for bad in ("https://evil.example/p.jpg", "http://simkl.in/p.jpg", "https://simkl.in.evil.example/p.jpg",
                "https://evilsimkl.in/p.jpg", "https://user@simkl.in/p.jpg"):
        assert poster_url(bad) is None and fanart_url(bad) is None, bad
    assert mapper._image({"image": {"medium": "https://static.tvmaze.com/uploads/images/medium_portrait/1/2.jpg"}})
    assert mapper._image({"image": {"medium": "https://evil.example/2.jpg"}}) is None
    assert mapper._image({"image": {"medium": "http://static.tvmaze.com/2.jpg"}}) is None


def test_patterns_match_the_whole_value_and_ascii_digits_only():
    """S17: `$` lets a trailing newline through, and `\\d` matches digits of other scripts."""
    from penguwatch.library import parse_title_ref
    from penguwatch.models import ServiceConfig
    from penguwatch.ratings import ID_FORMATS
    from penguwatch.release import iso_date
    from penguwatch.drivers.simkl import mapper
    arabic = "١٢٣٤٥٦"
    assert parse_title_ref("tt0072562\n") == ("imdb", "tt0072562", None)  # stripped first, as before
    assert parse_title_ref(f"tt{arabic}") is None
    assert not ID_FORMATS["imdb"].fullmatch(f"tt{arabic}")
    assert iso_date(f"{arabic[:4]}-01-02") is None and iso_date("2026-01-02") == "2026-01-02"
    assert mapper.released_on({"release_date": "01/02/2026\n"}) is None
    assert mapper.released_on({"release_date": "01/02/2026"}) == "2026-01-02"
    import pytest as _pytest
    with _pytest.raises(ValueError):
        ServiceConfig(id="bundle", name="Bundle", includes=["netflix\n"])
