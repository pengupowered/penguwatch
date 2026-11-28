"""PenguWatch's security wiring: the guards themselves are tested in homeguard (tests/test_security.py there);
these check that they are mounted on the real app with PenguWatch's profile (cookie, CSP, calendar key, quotas)."""

import hashlib
import hmac
import json
import os
import stat
import time

import pytest
from httpx import AsyncClient, ASGITransport

from penguwatch.main import app, security_config
from penguwatch.security import FileSessionStore, SecurityConfig, SecurityMiddleware, session_store_for
from tests.test_api import setup_test_app  # noqa: F401  (fixture)


@pytest.fixture
def token_mode(monkeypatch):
    monkeypatch.setattr(security_config, "access_token", "s3cret-token")
    return security_config


def client(**kw):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test", **kw)


# --- CSRF / DNS rebinding --------------------------------------------------------------------

@pytest.mark.asyncio
async def test_cross_origin_post_is_blocked(setup_test_app):
    async with client() as ac:
        blocked = await ac.post("/api/sync/review/mode", json={"enabled": False}, headers={"Origin": "http://evil.example"})
        assert blocked.status_code == 403
        # the change must not have happened
        assert (await ac.get("/api/sync/review")).json()["review_mode"] is True

        same = await ac.post("/api/sync/review/mode", json={"enabled": False}, headers={"Origin": "http://test"})
        assert same.status_code == 200
        no_origin = await ac.post("/api/sync/review/mode", json={"enabled": True})  # curl, scripts
        assert no_origin.status_code == 200


@pytest.mark.asyncio
async def test_unexpected_host_is_rejected(setup_test_app):
    async with client() as ac:
        res = await ac.get("/api/stats", headers={"Host": "evil.example.com"})
        assert res.status_code == 421


# --- access token ----------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_token_required_when_configured(setup_test_app, token_mode):
    async with client() as ac:
        assert (await ac.get("/api/stats")).status_code == 401
        assert (await ac.get("/api/health")).status_code == 200  # container health check stays open
        ok = await ac.get("/api/stats", headers={"Authorization": "Bearer s3cret-token"})
        assert ok.status_code == 200
        bad = await ac.get("/api/stats", headers={"Authorization": "Bearer nope"})
        assert bad.status_code == 401
        page = await ac.get("/", headers={"Accept": "text/html"})
        assert page.status_code == 303 and page.headers["location"] == "/login"


@pytest.mark.asyncio
async def test_login_sets_httponly_session_cookie(setup_test_app, token_mode):
    async with client() as ac:
        wrong = await ac.post("/login", data={"token": "wrong"})
        assert wrong.status_code == 401
        res = await ac.post("/login", data={"token": "s3cret-token"})
        assert res.status_code == 303
        cookie = res.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
        value = cookie.split(";")[0].split("=", 1)[1]
        authed = await ac.get("/api/stats", headers={"Cookie": f"wt_session={value}"})
        assert authed.status_code == 200
        # the cookie is not the token itself
        assert value != "s3cret-token"


@pytest.mark.asyncio
async def test_calendar_feed_uses_capability_key(setup_test_app, token_mode):
    async with client() as ac:
        assert (await ac.get("/api/calendar.ics")).status_code == 401
        ok = await ac.get(f"/api/calendar.ics?key={token_mode.calendar_key}")
        assert ok.status_code == 200 and "BEGIN:VCALENDAR" in ok.text
        assert (await ac.get("/api/calendar.ics?key=guess")).status_code == 401


# --- limits & headers ------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_body_size_cap(setup_test_app):
    async with client() as ac:
        res = await ac.post("/api/sync/review/mode", content=b"x" * (300 * 1024),
                            headers={"Content-Type": "application/json"})
        assert res.status_code == 413


@pytest.mark.asyncio
async def test_security_headers_present(setup_test_app):
    async with client() as ac:
        res = await ac.get("/api/stats")
        assert res.headers["x-content-type-options"] == "nosniff"
        assert "frame-ancestors 'self'" in res.headers["content-security-policy"]
        assert "object-src 'none'" in res.headers["content-security-policy"]
        assert res.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_quota_burning_endpoints_are_rate_limited(setup_test_app):
    from penguwatch.security import reset_rate_limits

    reset_rate_limits()
    async with client() as ac:
        codes = [(await ac.get("/api/drivers/simkl/diagnose")).status_code for _ in range(8)]
    # SIMKL is unreachable in tests (the probe records the failure) but the limiter must cut in at 6 per minute
    assert codes.count(429) == 2 and all(c != 429 for c in codes[:6])


@pytest.mark.asyncio
async def test_csp_forbids_inline_scripts(setup_test_app):
    async with client() as ac:
        csp = (await ac.get("/api/stats")).headers["content-security-policy"]
        page = await ac.get("/")
    script_src = next(p for p in csp.split(";") if p.strip().startswith("script-src"))
    assert "'unsafe-inline'" not in script_src and "'self'" in script_src
    # and the shipped UI really has none left (template and script)
    import re

    pattern = r'\son(click|change|error|input|submit|load)="'
    assert not re.search(pattern, page.text)
    async with client() as ac:
        js = (await ac.get("/static/app.js")).text
    assert not re.search(pattern, js)


# --- profile: values existing sign-ins and calendar links depend on ----------------------------

def test_calendar_derivation_is_unchanged_and_the_old_session_cookie_is_refused():
    """Calendar URLs issued before keep working (same HMAC of the same purpose). The session cookie from before signed
    sessions (a fixed HMAC of the token) no longer signs anyone in: people sign in once more."""
    cfg = SecurityConfig(access_token="tok")
    assert cfg.calendar_key == hmac.new(b"tok", b"wt-ics-v1", hashlib.sha256).hexdigest()[:32]
    assert cfg.session_valid(cfg.issue_session())
    assert not cfg.session_valid(hmac.new(b"tok", b"wt-session-v1", hashlib.sha256).hexdigest())


# --- sign out ----------------------------------------------------------------------------------

@pytest.fixture
def sessions(token_mode, monkeypatch, tmp_path):
    store = FileSessionStore(tmp_path / "data" / "sessions.json")
    monkeypatch.setattr(security_config, "session_store", store)
    return store


def _signed_in(seconds_ago: float = 1.0) -> str:
    """A cookie the app issued `seconds_ago` (made directly: the login throttle is shared by every test here)."""
    return security_config.issue_session(now_ms=int((time.time() - seconds_ago) * 1000))


def _cookie(value: str) -> dict:
    return {"Cookie": f"wt_session={value}"}


@pytest.mark.asyncio
async def test_session_endpoint_tells_the_page_whether_to_offer_sign_out(setup_test_app, sessions, monkeypatch):
    async with client() as ac:
        assert (await ac.get("/api/session", headers=_cookie(_signed_in()))).json() == {
            "sign_out": True, "sign_out_everywhere": True}
        by_bearer = await ac.get("/api/session", headers={"Authorization": "Bearer s3cret-token"})
        assert by_bearer.json() == {"sign_out": False, "sign_out_everywhere": False}
        assert (await ac.get("/api/session")).status_code == 401
        monkeypatch.setattr(security_config, "session_store", None)
        assert (await ac.get("/api/session", headers=_cookie(_signed_in()))).json() == {
            "sign_out": True, "sign_out_everywhere": False}
        monkeypatch.setattr(security_config, "access_token", "")
        assert (await ac.get("/api/session")).json() == {"sign_out": False, "sign_out_everywhere": False}


@pytest.mark.asyncio
async def test_sign_out_and_sign_out_everywhere(setup_test_app, sessions):
    async with client() as ac:
        mine, other = _signed_in(2), _signed_in(1)
        out = await ac.post("/logout", headers={"Origin": "http://test", **_cookie(mine)})
        assert out.status_code == 303 and out.headers["location"] == "/login" and "Max-Age=0" in out.headers["set-cookie"]
        assert (await ac.get("/api/stats", headers=_cookie(mine))).status_code == 401  # a copy of it is refused too
        assert (await ac.get("/api/stats", headers=_cookie(other))).status_code == 200
        everywhere = await ac.post("/logout?everywhere=1", headers={"Origin": "http://test", **_cookie(other)})
        assert everywhere.status_code == 303
        assert (await ac.get("/api/stats", headers=_cookie(other))).status_code == 401
        assert (await ac.get("/api/stats", headers={"Authorization": "Bearer s3cret-token"})).status_code == 200
        assert (await ac.get(f"/api/calendar.ics?key={security_config.calendar_key}")).status_code == 200
        assert json.loads(sessions.path.read_text())["not_before_ms"] > 0
        assert stat.S_IMODE(os.stat(sessions.path).st_mode) == 0o600
        cross = await ac.post("/logout", headers={"Origin": "http://evil.example", **_cookie(_signed_in())})
        assert cross.status_code == 403


def test_sign_outs_are_kept_next_to_the_database(tmp_path):
    store = session_store_for(str(tmp_path / "data" / "penguwatch.db"))
    assert isinstance(store, FileSessionStore) and store.path == tmp_path / "data" / "sessions.json"
    for memory in (":memory:", "file::memory:?cache=shared", "file:x?mode=memory"):
        assert session_store_for(memory) is None


@pytest.mark.asyncio
async def test_startup_gives_the_guards_the_session_store(tmp_path, monkeypatch):
    for var in ("SIMKL_ACCESS_TOKEN", "SIMKL_CLIENT_ID", "TMDB_API_KEY", "PENGUWATCH_NOTIFY_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PENGUWATCH_DB_PATH", str(tmp_path / "data" / "app.db"))
    monkeypatch.setattr(security_config, "session_store", None)
    try:
        async with app.router.lifespan_context(app):
            assert security_config.session_store.path == tmp_path / "data" / "sessions.json"
    finally:
        if hasattr(app.state, "container"):
            del app.state.container


def test_env_prefix_is_penguwatch(monkeypatch):
    monkeypatch.setenv("PENGUWATCH_ACCESS_TOKEN", "abc")
    monkeypatch.setenv("PENGUWATCH_ALLOWED_HOSTS", "Watch.Example.com")
    cfg = SecurityConfig.from_env()
    assert cfg.access_token == "abc" and cfg.allowed_hosts == ["watch.example.com"]


@pytest.mark.asyncio
async def test_sign_in_page_and_rejections_carry_the_security_headers(setup_test_app, token_mode):
    async with client() as ac:
        responses = [await ac.get("/login"), await ac.get("/api/stats"),
                     await ac.get("/api/stats", headers={"Host": "evil.example.com"})]
    assert [r.status_code for r in responses] == [200, 401, 421]
    for res in responses:
        assert "frame-ancestors 'self'" in res.headers["content-security-policy"]
        assert res.headers["x-frame-options"] == "SAMEORIGIN" and res.headers["referrer-policy"] == "same-origin"
        assert res.headers.get_list("cache-control") == ["no-store"]
        assert "x-xss-protection" not in res.headers
    login = responses[0].text
    assert "PenguWatch - sign in" in login and 'rel="manifest" href="/manifest.webmanifest"' in login


@pytest.mark.asyncio
async def test_non_ascii_credentials_are_unauthorized_not_an_error(setup_test_app, token_mode):
    async with client() as ac:
        res = await ac.get("/api/stats", headers={"Authorization": "Bearer caf\u00e9".encode("latin-1")})
        assert res.status_code == 401
        assert (await ac.get("/api/calendar.ics?key=caf%C3%A9")).status_code == 401


@pytest.mark.asyncio
async def test_favicon_is_public_so_the_sign_in_page_asks_without_an_error(setup_test_app, token_mode):
    async with client() as ac:
        res = await ac.get("/favicon.ico")
    assert res.status_code == 200 and res.headers["content-type"] == "image/x-icon" and res.content[:4] == b"\x00\x00\x01\x00"


@pytest.mark.asyncio
async def test_the_page_leaves_for_the_sign_in_page_on_homeguards_refusal(setup_test_app, token_mode):
    """api.js goes to /login on a 401 that carries homeguard's challenge, and only on that one."""
    import re
    from pathlib import Path

    js = (Path(__file__).resolve().parent.parent / "src/penguwatch/web/static/js/api.js").read_text(encoding="utf-8")
    assert 'res.status === 401 && /^Bearer realm=/i.test(res.headers.get("www-authenticate") || "")' in js
    assert 'window.location.assign("/login")' in js and "if (signInRefused(res)) sessionEnded();" in js
    assert "if (leaving) return;" in js  # once
    async with client() as ac:
        refused = await ac.get("/api/stats", headers={"Cookie": f"wt_session={security_config.issue_session(now_ms=1)}"})
    assert refused.status_code == 401 and re.match(r"Bearer realm=", refused.headers["www-authenticate"], re.I)


# --- a short access token ----------------------------------------------------------------------------------------

TOKEN_19 = "Ab3dEf6hIj9lMn2pQrS"  # 19 characters


def short_token_log(caplog, token):
    caplog.clear()
    with caplog.at_level("DEBUG", logger="penguwatch.security"):
        SecurityConfig(access_token=token).warn_if_short_token()
    return [r for r in caplog.records if r.name == "penguwatch.security"]


def test_a_token_of_19_characters_warns_once_with_its_length_and_never_the_token(caplog):
    assert len(TOKEN_19) == 19
    (record,) = short_token_log(caplog, TOKEN_19)
    text = record.getMessage()
    assert record.levelname == "WARNING"
    assert "only 19 characters" in text and "openssl rand -hex 24" in text and "20 or more" in text
    for part in (TOKEN_19, TOKEN_19[:5], TOKEN_19[-5:], TOKEN_19[5:11]):
        assert part not in caplog.text, part


def test_a_token_of_20_characters_is_fine(caplog):
    assert short_token_log(caplog, TOKEN_19 + "t") == []
    assert SecurityConfig(access_token=TOKEN_19 + "t").short_token is False
    assert SecurityConfig(access_token=TOKEN_19).short_token is True


def test_no_token_keeps_the_existing_warning_and_is_not_called_short(caplog):
    cfg = SecurityConfig(access_token="")
    assert short_token_log(caplog, "") == [] and cfg.short_token is False
    caplog.clear()
    with caplog.at_level("WARNING", logger="penguwatch.security"):
        SecurityMiddleware(None, cfg)
    assert "No PENGUWATCH_ACCESS_TOKEN set" in caplog.text and "only" not in caplog.text


@pytest.mark.asyncio
async def test_the_system_api_says_when_the_token_is_short(setup_test_app, monkeypatch):
    async with client() as ac:
        assert (await ac.get("/api/system")).json()["security"]["short_token"] is False  # no token set
        monkeypatch.setattr(security_config, "access_token", TOKEN_19)
        headers = {"Authorization": f"Bearer {TOKEN_19}"}
        assert (await ac.get("/api/system", headers=headers)).json()["security"]["short_token"] is True
        monkeypatch.setattr(security_config, "access_token", TOKEN_19 + "t")
        headers = {"Authorization": f"Bearer {TOKEN_19}t"}
        assert (await ac.get("/api/system", headers=headers)).json()["security"]["short_token"] is False


def test_the_settings_page_gets_the_same_flag():
    from types import SimpleNamespace
    from penguwatch.api.settings import _short_token
    assert _short_token(SimpleNamespace(security=SecurityConfig(access_token=TOKEN_19))) is True
    assert _short_token(SimpleNamespace(security=SecurityConfig(access_token=TOKEN_19 + "t"))) is False
    assert _short_token(SimpleNamespace(security=SecurityConfig(access_token=""))) is False
    assert _short_token(SimpleNamespace(security=None)) is False


# --- the read token (PENGUWATCH_READ_TOKEN): reads the API and calls MCP, never writes, never throttled ---------------

READ_TOKEN = "rt-" + "0123456789abcdef" * 3  # 51 characters
READER = {"Authorization": f"Bearer {READ_TOKEN}"}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def reader_mode(token_mode, monkeypatch):
    from penguwatch.security import read_token_digest

    monkeypatch.setattr(security_config, "read_token_hash", read_token_digest(READ_TOKEN))
    return security_config


def _mcp(method, params=None):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params else {})})


def _concrete(path: str) -> str:
    """A route's path with every {parameter} filled in."""
    import re

    return re.sub(r"\{[^}]+\}", "1", path)


def _walk(routes, prefix=""):
    """(path, methods) of every route, descending into included routers (recent FastAPI keeps them as _IncludedRouter
    objects with the prefix in include_context; older versions flatten them, as tests/characterization.py says)."""
    for route in routes:
        original = getattr(route, "original_router", None)
        if original is not None:
            yield from _walk(original.routes, prefix + (getattr(getattr(route, "include_context", None), "prefix", "")
                                                        or ""))
        elif getattr(route, "methods", None):
            yield prefix + route.path, route.methods


def _app_routes():
    """(method, path) of every route the app has, with path parameters filled in."""
    return sorted({(method, _concrete(path)) for path, methods in _walk(app.routes) for method in methods})


@pytest.mark.asyncio
async def test_the_read_token_reads_the_api_and_calls_every_mcp_tool(setup_test_app, container, reader_mode):
    from tests.mcp_helpers import TOOL_CALLS

    container.config.mcp.enabled = True
    async with client() as ac:
        for path in ("/api/stats", "/api/shows", "/api/system", "/api/up-next", "/metrics", "/openapi.json"):
            assert (await ac.get(path, headers=READER)).status_code == 200, path
        assert (await ac.head("/api/stats", headers=READER)).status_code != 403
        listed = await ac.post("/mcp", content=_mcp("tools/list"), headers={**MCP_HEADERS, **READER})
        assert listed.status_code == 200
        assert {t["name"] for t in listed.json()["result"]["tools"]} == {name for name, _ in TOOL_CALLS}
        for name, arguments in TOOL_CALLS:
            res = await ac.post("/mcp", content=_mcp("tools/call", {"name": name, "arguments": arguments}),
                                headers={**MCP_HEADERS, **READER})
            assert res.status_code == 200 and "error" not in res.json(), (name, res.text)
        # it is not the access token: no sign-in page password, no sign-out, no calendar feed, no bulk export
        assert (await ac.post("/login", data={"token": READ_TOKEN})).status_code == 401
        assert (await ac.get("/api/session", headers=READER)).json() == {"sign_out": False, "sign_out_everywhere": False}
        for path in ("/api/calendar.ics", "/api/export/backup.db", "/api/export/library.csv", "/"):
            assert (await ac.get(path, headers=READER)).status_code == 403, path


@pytest.mark.asyncio
async def test_the_read_token_is_refused_on_every_write(setup_test_app, container, reader_mode, sessions):
    """Every route of the app with a method other than GET and HEAD, the only exception POST /mcp (its tools only
    read): 403 from the guards, so the route never runs. Signing out everywhere too."""
    container.config.mcp.enabled = True
    writes = [(m, p) for m, p in _app_routes() if m not in ("GET", "HEAD") and (m, p) != ("POST", "/mcp")]
    assert {m for m, _ in writes} >= {"POST", "PUT", "PATCH", "DELETE"} and len(writes) > 30, writes
    async with client() as ac:
        stats = (await ac.get("/api/stats", headers=READER)).json()
        for method, path in writes:
            res = await ac.request(method, path, json={}, headers=READER)
            assert res.status_code == 403, (method, path, res.status_code)
            assert "read token can only read" in res.json()["detail"], (method, path)
        # sign out everywhere needs a sign-in (plain /logout only clears the sending browser's cookie: a reader has none)
        assert (await ac.post("/logout?everywhere=1", headers=READER)).status_code == 403
        assert not sessions.path.exists()
        assert (await ac.get("/api/stats", headers=READER)).json() == stats
        # the access token still writes
        same = await ac.post("/api/sync/review/mode", json={"enabled": False},
                             headers={"Authorization": "Bearer s3cret-token"})
        assert same.status_code == 200


@pytest.mark.asyncio
async def test_the_read_token_is_never_throttled(setup_test_app, container, reader_mode):
    """Five wrong tokens a minute from one address throttle it (under rootless Podman every client shares one): the
    access token is then not compared, but the read token keeps reading and calling MCP."""
    container.config.mcp.enabled = True
    async with client() as ac:
        for _ in range(5):
            assert (await ac.get("/api/stats", headers={"Authorization": "Bearer guess"})).status_code == 401
        assert (await ac.get("/api/stats", headers={"Authorization": "Bearer guess"})).status_code == 429
        assert (await ac.get("/api/stats", headers={"Authorization": "Bearer s3cret-token"})).status_code == 429
        for _ in range(10):
            assert (await ac.get("/api/stats", headers=READER)).status_code == 200
            res = await ac.post("/mcp", content=_mcp("tools/call", {"name": "up_next", "arguments": {}}),
                                headers={**MCP_HEADERS, **READER})
            assert res.status_code == 200
        wrong_reader = {"Authorization": "Bearer " + READ_TOKEN[:-1] + "x"}  # a wrong one is a counted failure
        assert (await ac.get("/api/stats", headers=wrong_reader)).status_code == 429



@pytest.mark.asyncio
@pytest.mark.parametrize("secret", ["", "a-random-session-secret"])
async def test_the_read_token_never_gets_the_calendar_key(setup_test_app, container, reader_mode, monkeypatch, secret):
    """The read token may not open the calendar feed, so it must not read its key either: without a session secret the
    key is HMAC(access token, "wt-ics-v1"), an offline check of guesses of the access token, and with or without one
    it would keep opening the feed after the read token is removed. No GET the reader may make carries the key, the
    access token or a sign-in cookie; the owner still gets the feed's URL on /api/system."""
    monkeypatch.setattr(security_config, "session_secret", secret)
    key = security_config.calendar_key
    cookie = security_config.issue_session()
    owner = {"Authorization": "Bearer s3cret-token"}
    gets = [p for m, p in _app_routes() if m == "GET"]
    assert "/api/system" in gets and len(gets) > 30, gets
    async with client() as ac:
        sysinfo = await ac.get("/api/system", headers=READER)
        assert sysinfo.status_code == 200 and sysinfo.json()["calendar_feed"] is None
        assert (await ac.get("/api/system", headers=owner)).json()["calendar_feed"] == f"/api/calendar.ics?key={key}"
        for path in gets:
            res = await ac.get(path, headers=READER)
            for secret_value in (key, "s3cret-token", cookie.rsplit(".", 1)[1]):
                assert secret_value not in res.text, (path, res.status_code)
        mcp_text = ""
        container.config.mcp.enabled = True
        from tests.mcp_helpers import TOOL_CALLS
        for name, arguments in TOOL_CALLS:
            res = await ac.post("/mcp", content=_mcp("tools/call", {"name": name, "arguments": arguments}),
                                headers={**MCP_HEADERS, **READER})
            mcp_text += res.text
        assert key not in mcp_text and "s3cret-token" not in mcp_text



@pytest.mark.asyncio
async def test_the_read_token_cannot_make_the_owner_s_outside_calls(setup_test_app, container, reader_mode):
    """Reads that ask the outside services with the owner's credentials, or spend shared rate limits, need the access
    token: discover, the catalogue search, a driver's diagnosis, an episode list's refresh. The stored episode list
    and every MCP tool (test above) stay the reader's."""
    owner = {"Authorization": "Bearer s3cret-token"}
    async with client() as ac:
        sid = (await ac.post("/api/shows", json={"title": "Slow Horses", "status": "watching"}, headers=owner)).json()["id"]
        denied = ["/api/discover/trending", "/api/discover/recommendations?refresh=1", "/api/catalog/search?q=dune",
                  "/api/drivers/simkl/diagnose", "/api/DISCOVER/trending", "/api//catalog/search?q=x",
                  f"/api/shows/{sid}/episodes?refresh=true", f"/api/shows/{sid}/episodes?refresh=1"]
        for path in denied:
            res = await ac.get(path, headers=READER)
            assert res.status_code == 403, (path, res.status_code)
            assert (await ac.get(path, headers=owner)).status_code != 403, path
        for path in (f"/api/shows/{sid}/episodes", f"/api/shows/{sid}/episodes?refresh=false", "/api/drivers",
                     "/api/drivers/simkl/status"):
            assert (await ac.get(path, headers=READER)).status_code == 200, path


def _env(monkeypatch, **values):
    for name in ("PENGUWATCH_ACCESS_TOKEN", "PENGUWATCH_READ_TOKEN", "PENGUWATCH_SESSION_SECRET",
                 "PENGUWATCH_VIEW_WITHOUT_TOKEN", "PENGUWATCH_COOKIE_SECURE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(f"PENGUWATCH_{name}", value)
    return SecurityConfig.from_env()


def test_the_read_token_and_session_secret_come_from_the_environment(monkeypatch, caplog):
    from penguwatch.security import read_token_digest

    plain = _env(monkeypatch, ACCESS_TOKEN="a-token-of-twenty-chars")
    assert plain.read_token_hash == "" and plain.session_secret == "" and not plain.view_without_token
    assert plain.describe()["read_token"] is False
    cfg = _env(monkeypatch, ACCESS_TOKEN="a-token-of-twenty-chars", READ_TOKEN=f"  {READ_TOKEN} ",
               SESSION_SECRET="a-random-session-secret")
    assert cfg.read_token_hash == read_token_digest(READ_TOKEN) and cfg.session_secret == "a-random-session-secret"
    assert cfg.describe()["read_token"] is True
    with caplog.at_level("WARNING", logger="penguwatch.security"):
        short = _env(monkeypatch, ACCESS_TOKEN="a-token-of-twenty-chars", READ_TOKEN="r" * 31, SESSION_SECRET="s" * 15)
        same = _env(monkeypatch, ACCESS_TOKEN="t" * 40, READ_TOKEN="t" * 40)
        viewing = _env(monkeypatch, ACCESS_TOKEN="a-token-of-twenty-chars", VIEW_WITHOUT_TOKEN="1")
    assert short.read_token_hash == "" and short.session_secret == "" and same.read_token_hash == ""
    assert viewing.view_without_token is False and viewing.describe()["view_without_token"] is False
    assert "PENGUWATCH_READ_TOKEN is only 31 characters; it is ignored" in caplog.text
    assert "PENGUWATCH_SESSION_SECRET is only 15 characters; it is ignored" in caplog.text
    assert "PENGUWATCH_READ_TOKEN is the access token; it is ignored" in caplog.text
    assert "PENGUWATCH_VIEW_WITHOUT_TOKEN is not offered" in caplog.text
    assert "r" * 31 not in caplog.text and "s" * 15 not in caplog.text and "t" * 40 not in caplog.text


# --- upgrading: existing sign-ins and calendar links keep working; HSTS with secure cookies --------------------------

def _cookie_before_the_update(token: str, issued_ms: int) -> str:
    """The session cookie homeguard 82f1127 (PenguWatch up to this update) issued, made by its formula, not by the
    code under test: "2.<issued>.<HMAC-SHA256 of "2|<issued>">", keyed with HMAC(token, label + session purpose)."""
    key = hmac.new(token.encode(), b"homeguard-session-key-v2|wt-session-v1", hashlib.sha256).digest()
    return f"2.{issued_ms}.{hmac.new(key, f'2|{issued_ms}'.encode(), hashlib.sha256).hexdigest()}"


@pytest.mark.asyncio
async def test_a_cookie_and_calendar_key_from_before_the_update_still_work(setup_test_app, monkeypatch):
    """Nobody is signed out by the update and the subscribed calendar URL keeps working, with a read token set too.
    Only a session secret (opt-in) changes both, and says so in the docs."""
    token = "an-owner-token-of-24-chr"
    old_cookie = _cookie_before_the_update(token, int((time.time() - 3600) * 1000))
    old_key = hmac.new(token.encode(), b"wt-ics-v1", hashlib.sha256).hexdigest()[:32]
    monkeypatch.setattr(security_config, "access_token", token)
    for read_token in ("", READ_TOKEN):
        monkeypatch.setattr(security_config, "read_token_hash", "")
        if read_token:
            from penguwatch.security import read_token_digest
            monkeypatch.setattr(security_config, "read_token_hash", read_token_digest(read_token))
        async with client() as ac:
            assert (await ac.get("/api/stats", headers=_cookie(old_cookie))).status_code == 200
            feed = await ac.get(f"/api/calendar.ics?key={old_key}")
            assert feed.status_code == 200 and "BEGIN:VCALENDAR" in feed.text
    monkeypatch.setattr(security_config, "session_secret", "a-random-session-secret")
    async with client() as ac:
        assert (await ac.get("/api/stats", headers=_cookie(old_cookie))).status_code == 401
        assert (await ac.get(f"/api/calendar.ics?key={old_key}")).status_code == 401
        assert (await ac.get(f"/api/calendar.ics?key={security_config.calendar_key}")).status_code == 200


@pytest.mark.asyncio
async def test_hsts_only_with_secure_cookies(setup_test_app, token_mode, monkeypatch):
    async with client() as ac:
        for res in (await ac.get("/api/health"), await ac.get("/login"), await ac.get("/api/stats")):
            assert "strict-transport-security" not in res.headers
        monkeypatch.setattr(security_config, "cookie_secure", True)
        for res in (await ac.get("/api/health"), await ac.get("/login"), await ac.get("/api/stats"),
                    await ac.get("/api/stats", headers={"Authorization": "Bearer s3cret-token"})):
            assert res.headers["strict-transport-security"] == "max-age=31536000"
    assert _env(monkeypatch, COOKIE_SECURE="1").cookie_secure is True


IMG = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image",
       "Referer": "https://evil.example/"}  # what a browser sends for <img src=http://<ip>:8080/api/calendar.ics?key=x>


def _calendar_key_of(token: str) -> str:
    return hmac.new(token.encode(), b"wt-ics-v1", hashlib.sha256).hexdigest()[:32]


@pytest.mark.asyncio
async def test_a_page_loading_wrong_calendar_keys_cannot_lock_out_sign_in(setup_test_app, monkeypatch):
    """Under rootless Podman every client has one address, and any page the owner opens can load <img src=http://<ip>:
    8080/api/calendar.ics?key=x> (a GET: no Origin check). Wrong calendar keys have a throttle of their own: they stop
    only calendar keys, never the sign-in page or a script's Bearer token."""
    owner_token = "an-owner-token-of-24-chr"
    monkeypatch.setattr(security_config, "access_token", owner_token)
    async with client() as ac:
        assert (await ac.post("/login", data={"token": "x"}, headers={"Origin": "https://evil.example"})).status_code == 403
        for _ in range(5):
            assert (await ac.get("/api/calendar.ics?key=x", headers=IMG)).status_code == 401
        assert (await ac.get("/api/calendar.ics?key=x", headers=IMG)).status_code == 429
        login = await ac.post("/login", data={"token": owner_token}, headers={"Origin": "http://test"})
        assert login.status_code == 303
        assert (await ac.get("/api/stats", headers={"Authorization": f"Bearer {owner_token}"})).status_code == 200


@pytest.mark.asyncio
async def test_with_a_session_secret_the_calendar_apps_keep_working_while_wrong_keys_are_throttled(setup_test_app,
                                                                                                  monkeypatch):
    """With PENGUWATCH_SESSION_SECRET the calendar key is derived from that random secret, so it cannot be found by
    guessing the token: the right key is accepted while the address's calendar keys are throttled. Without one, it
    waits out the minute like any other key (see the next test)."""
    monkeypatch.setattr(security_config, "access_token", "s3cret-token")
    monkeypatch.setattr(security_config, "session_secret", "a-random-session-secret")
    async with client() as ac:
        for _ in range(5):
            assert (await ac.get("/api/calendar.ics?key=x", headers=IMG)).status_code == 401
        assert (await ac.get("/api/calendar.ics?key=x")).status_code == 429
        feed = await ac.get(f"/api/calendar.ics?key={security_config.calendar_key}")
        assert feed.status_code == 200 and "BEGIN:VCALENDAR" in feed.text
    monkeypatch.setattr(security_config, "session_secret", "")
    async with client() as ac:
        assert (await ac.get(f"/api/calendar.ics?key={security_config.calendar_key}")).status_code == 429


@pytest.mark.asyncio
async def test_a_long_weak_token_cannot_be_guessed_through_the_calendar_link(setup_test_app, monkeypatch):
    """The calendar key without a session secret is HMAC(token, "wt-ics-v1"): every guess of the token gives a key to
    try. A token of 21 characters is not therefore random: once the address's calendar keys are throttled, its keys
    are refused without being compared, the right one too, so the link is no faster a check of guesses than Bearer."""
    owner_token = "penguwatch-password-1"
    monkeypatch.setattr(security_config, "access_token", owner_token)
    guesses = [f"penguwatch-password-{n}" for n in range(2, 40)] + [owner_token]
    async with client() as ac:
        statuses = [(await ac.get(f"/api/calendar.ics?key={_calendar_key_of(g)}")).status_code for g in guesses]
    assert statuses[:5] == [401] * 5 and set(statuses[5:]) == {429}, statuses
