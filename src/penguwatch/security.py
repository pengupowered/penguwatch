"""Request guards for PenguWatch: the shared homeguard guards plus this app's profile.

The guards themselves (Host allow-list, Origin/CSRF check, access token and session cookie, body caps, the throttle
of failed sign-ins, rate limits, security headers) live in the vendored `homeguard` package; edit them upstream, not
here. This module declares what is specific to PenguWatch (its profile, what the read token may do, the variables
PENGUWATCH_READ_TOKEN and PENGUWATCH_SESSION_SECRET) and re-exports the names the rest of the app imports.
"""

import base64
import dataclasses
import hashlib
import logging
import os
import re
from pathlib import Path
from typing import Optional

from homeguard.security import (
    LOGIN_PAGE,
    AppProfile,
    CacheRule,
    FileSessionStore,
    LoginThrottle,
    SecurityMiddleware,
    ViewerPolicy,
    can_edit,
    host_allowed,
    origin_allowed,
    rate_limit,
    read_token_digest,
    reset_rate_limits,
    session_status,
)
from homeguard.security import SecurityConfig as _BaseConfig

__all__ = ["MIN_TOKEN_LENGTH", "MIN_READ_TOKEN_LENGTH", "CSP", "PROFILE", "PUBLIC_PATHS", "READER_POLICY",
           "SESSION_COOKIE", "FileSessionStore", "LoginThrottle", "SecurityConfig", "SecurityMiddleware", "can_edit",
           "host_allowed",
           "origin_allowed", "rate_limit", "reset_rate_limits", "session_status", "session_store_for"]


def _login_style_hash() -> str:
    """The sign-in page (homeguard's LOGIN_PAGE) carries one <style> block of its own: it is allowed by its hash, so
    style-src needs no 'unsafe-inline'. The page and the dashboard have no other inline style (tests check it)."""
    style = re.search(r"<style>(.*?)</style>", LOGIN_PAGE.format(title="", head_extra="", error=""), re.S).group(1)
    return "'sha256-" + base64.b64encode(hashlib.sha256(style.encode()).digest()).decode() + "'"


CSP = (
    "default-src 'self'; "
    "img-src 'self' data: https:; "
    # No inline styles: the dashboard's are in stylesheets (and set as CSSOM properties from scripts)
    f"style-src 'self' {_login_style_hash()}; "
    # No inline scripts or handlers anywhere: the dashboard uses delegated data-call/data-action listeners.
    "script-src 'self'; "
    "connect-src 'self'; font-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "worker-src 'self'; manifest-src 'self'; "
    "form-action 'self'; frame-ancestors 'self'"
)

# Open even when a token is configured: container health check, login page, the two installable-app files
# (manifest and service worker; they contain no user data) and the icon browsers ask for on the sign-in page. /static/ is open too (homeguard's default prefix).
PUBLIC_PATHS = ("/api/health", "/login", "/manifest.webmanifest", "/sw.js", "/favicon.ico")

CALENDAR_PURPOSE = "wt-ics-v1"

MIN_TOKEN_LENGTH = 20  # shorter tokens are guessable: the System tab and the log say so (the guards still accept them)
# The read token is never throttled (a correct one is compared before the throttle is asked), so it must be out of reach
# of guessing at full speed: a shorter one is ignored, with an error in the log.
MIN_READ_TOKEN_LENGTH = 32
MIN_SESSION_SECRET_LENGTH = 16  # homeguard refuses a shorter one; PenguWatch ignores it with an error instead

# What the read token (PENGUWATCH_READ_TOKEN) may do: read the API, /metrics and the API reference (GET and HEAD), and
# POST /mcp (every MCP tool only reads). Never a write. Not the bulk exports (a whole database copy, the library as
# CSV: they need the access token), and not the calendar feed's signed link (homeguard never lets a reader use a
# signed-link path; the feed has its own key). Not the reads that ask outside services with the owner's credentials
# or spend shared rate limits: discover (trending, recommendations), the catalogue search and a driver's diagnosis
# (an episode list's refresh=true is refused by its route: api.deps.owner_refresh). Viewing without any token
# (PENGUWATCH_VIEW_WITHOUT_TOKEN) is not offered: the policy is only the read token's.
READER_POLICY = ViewerPolicy(
    allow=("/api/**", "/metrics", "/openapi.json"),
    deny=("/api/export/**", "/api/discover/**", "/api/catalog/**", "/api/drivers/*/diagnose"),
    reader_post=("/mcp",),
)

PROFILE = AppProfile(
    slug="penguwatch",
    title="PenguWatch",
    env_prefix="PENGUWATCH",
    cookie_name="wt_session",
    session_purpose="wt-session-v1",  # part of the cookie's signing key: changing it signs every browser out
    csp=CSP,
    public_paths=PUBLIC_PATHS,
    referrer_policy="same-origin",
    # The sign-in page in the dashboard's look and theme (static/login.css overrides homeguard's own style block)
    login_head_extra=('<link rel="manifest" href="/manifest.webmanifest"><script src="/static/theme.js"></script>'
                      '<link rel="stylesheet" href="/static/tokens.css"><link rel="stylesheet" href="/static/login.css">'),
    no_token_warning=(
        "No PENGUWATCH_ACCESS_TOKEN set: anyone who can reach this port can read and change your "
        "library and your tracker account link. Set a token if the port is reachable beyond this PC."
    ),
    # Calendar apps can't send headers, so the feed is also reachable with ?key=<calendar_key>.
    capabilities={"/api/calendar.ics": CALENDAR_PURPOSE},
    viewer_policy=READER_POLICY,
    cache_rules=(
        # the MCP endpoint's answers are the user's data, for one caller: never stored by a cache in between
        CacheRule("/mcp", "no-store"),
        # content-addressed: the hash is part of the path, so the bytes behind it never change.
        # Errors are never cached: a 404 for an old hash must not outlive a rollback.
        CacheRule("/static/v/", "public, max-age=31536000, immutable", "no-store"),
        # unversioned module files: always revalidate (only reached by a stale or hand-typed URL)
        CacheRule("/static/js/", "no-cache"),
        # asset URLs carry ?v=<content hash>, so a change in content changes the URL
        CacheRule("/static/", "public, max-age=86400"),
    ),
)

SESSION_COOKIE = PROFILE.cookie_name


def session_store_for(db_path: str) -> Optional[FileSessionStore]:
    """Where sign-outs (POST /logout, and "sign out everywhere") are kept: sessions.json next to the database, in the
    data directory. None for an in-memory database (tests): there is no data directory, so a sign-out only clears
    the browser's cookie and "sign out everywhere" is off."""
    if db_path == ":memory:" or db_path.startswith("file::memory:") or "mode=memory" in db_path:
        return None
    return FileSessionStore(Path(db_path).parent / "sessions.json")


_log = logging.getLogger(f"{PROFILE.slug}.security")


def _read_token_hash(read_token: str, access_token: str) -> str:
    """read_token_digest(PENGUWATCH_READ_TOKEN), or "" when it is unset or unusable (an error in the log, never the
    value): shorter than MIN_READ_TOKEN_LENGTH, or the access token itself (that would make the owner's Bearer token
    read-only)."""
    if not read_token:
        return ""
    if len(read_token) < MIN_READ_TOKEN_LENGTH:
        _log.error(f"PENGUWATCH_READ_TOKEN is only {len(read_token)} characters; it is ignored. Use "
                   f"{MIN_READ_TOKEN_LENGTH} or more random characters, e.g. the output of `openssl rand -hex 24`")
        return ""
    if read_token == access_token:
        _log.error("PENGUWATCH_READ_TOKEN is the access token; it is ignored. Make a different random one")
        return ""
    return read_token_digest(read_token)


class SecurityConfig(_BaseConfig):
    PROFILE = PROFILE

    @classmethod
    def from_env(cls, session_store=None):
        """homeguard's variables, plus PENGUWATCH_READ_TOKEN (a second, read-only token: READER_POLICY) and
        PENGUWATCH_SESSION_SECRET (keys the sign-in cookies and the calendar key instead of the token). Both are off
        when unset, and then nothing changes: the same cookies and the same calendar key. One that cannot be used is
        ignored with an error in the log; it never stops the start."""
        base = super().from_env(session_store)
        if base.view_without_token:
            _log.warning("PENGUWATCH_VIEW_WITHOUT_TOKEN is not offered by PenguWatch and is ignored: without the access "
                         "token (or the read token) nothing can be read")
        secret = os.getenv("PENGUWATCH_SESSION_SECRET", "").strip()
        if secret and len(secret) < MIN_SESSION_SECRET_LENGTH:
            _log.error(f"PENGUWATCH_SESSION_SECRET is only {len(secret)} characters; it is ignored. Use "
                       f"{MIN_SESSION_SECRET_LENGTH} or more random characters (`openssl rand -hex 24`)")
            secret = ""
        read_hash = _read_token_hash(os.getenv("PENGUWATCH_READ_TOKEN", "").strip(), base.access_token)
        return dataclasses.replace(base, view_without_token=False, session_secret=secret, read_token_hash=read_hash)

    @property
    def short_token(self) -> bool:
        """A token is set and has fewer than MIN_TOKEN_LENGTH characters."""
        return 0 < len(self.access_token) < MIN_TOKEN_LENGTH

    def describe(self):
        return {**super().describe(), "short_token": self.short_token}

    def warn_if_short_token(self) -> None:
        """Logs one warning at start-up when the token is short. Says how long it is, never what it is."""
        if self.short_token:
            logging.getLogger(f"{PROFILE.slug}.security").warning(
                f"PENGUWATCH_ACCESS_TOKEN is only {len(self.access_token)} characters; use {MIN_TOKEN_LENGTH} or more "
                "random characters, e.g. the output of `openssl rand -hex 24`")

    @property
    def calendar_key(self) -> str:
        return self.capability_key(CALENDAR_PURPOSE)
