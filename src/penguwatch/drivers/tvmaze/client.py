"""HTTP client for the TVmaze API (https://www.tvmaze.com/api): no key, at least 20 calls per 10 seconds per address.

One shared connection (TVmaze blocks addresses that hold several idle ones), a rate limiter under the published
limit, a descriptive User-Agent, and a retry with back-off on 429 and 5xx (honouring Retry-After)."""

import asyncio
import logging
import time
from typing import Any, Callable, Dict, Optional

import httpx

from penguwatch import telemetry
from penguwatch.drivers import guard
from penguwatch.drivers.guard import MB, TooLargeReply, fmt_limit
from penguwatch.drivers.ratelimit import RateLimiter

logger = logging.getLogger("penguwatch.drivers.tvmaze.client")

BASE_URL = "https://api.tvmaze.com"
MAX_RETRY_WAIT = 30.0
EPISODES_LIMIT_MB = 64  # default of the one setting: tvmaze.max_episode_list_reply_mb
OTHER_LIMIT = 16 * MB   # every other TVmaze call (search, details, lookup, schedule): answers of a few KB


class TvmazeError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(f"TVmaze HTTP {status_code}: {message}")
        self.status_code = status_code
        self.message = message


class TvmazeReplyTooLarge(TvmazeError, TooLargeReply):
    """TVmaze's reply to this call is over the size limit. Not retried: the same call would be as large again."""

    service = "TVmaze"

    def __init__(self, group: str, limit_bytes: int, what: str, declared: bool = False):
        self.group, self.limit_bytes, self.what = group, limit_bytes, what
        if group == "episodes":
            self.setting, self.setting_label = "tvmaze.max_episode_list_reply_mb", "Largest episode list reply"
        else:
            self.setting = self.setting_label = None
        why = "TVmaze says the reply is over" if declared else "the reply is over"
        message = f"{what}: {why} the {fmt_limit(limit_bytes)} limit"
        super().__init__(200, message)
        Exception.__init__(self, f"TVmaze: {message}")


class TvmazeRedirectRefused(TvmazeError):
    """TVmaze answered with a redirect to another host (or too many redirects); nothing was sent there."""


class TvmazeClient:
    def __init__(self, *, app_version: str = "0", timeout_seconds: float = 20.0, rate_calls: int = 18,
                 rate_window: float = 10.0, retries: int = 2, retry_base_delay: float = 3.0,
                 limiter: Optional[RateLimiter] = None, sleep: Callable[[float], Any] = asyncio.sleep,
                 episodes_limit_mb: int = EPISODES_LIMIT_MB):
        self.user_agent = f"PenguWatch/{app_version} (self-hosted; +https://www.tvmaze.com/api)"
        self.timeout = timeout_seconds
        self.retries = retries
        self.retry_base_delay = retry_base_delay
        self.limiter = limiter or RateLimiter(rate_calls, rate_window)
        self._sleep = sleep
        self._http: Optional[httpx.AsyncClient] = None
        self.on_request = None  # callback(service, path, http_status, seconds); status 0 = network error
        # group ("episodes" | "other") -> the limit in bytes, read at every call (the driver points it at its live options)
        self.reply_limit: Callable[[str], int] = (
            lambda group: episodes_limit_mb * MB if group == "episodes" else OTHER_LIMIT)

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                timeout=self.timeout, follow_redirects=False,  # guard.fetch follows /lookup's redirect to the show (same host only)
                limits=httpx.Limits(max_connections=2, max_keepalive_connections=1),
                headers={"User-Agent": self.user_agent, "Accept": "application/json"})
        return self._http

    async def aclose(self) -> None:
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()

    def _observe(self, path: str, status: int, seconds: float) -> None:
        if self.on_request:
            try:
                self.on_request("tvmaze", path, status, seconds)
            except Exception:  # telemetry must never break a call
                pass

    async def _send(self, path: str, params: Optional[Dict[str, Any]], attempt: int, group: str = "other",
                    what: Optional[str] = None) -> httpx.Response:
        await self.limiter.wait()
        limit = self.reply_limit(group)
        what = what or f"GET {path}"
        try:
            return await guard.fetch(
                self._client(), "GET", f"{BASE_URL}{path}", limit=limit, path=path, params=params,
                span=lambda m, p, hop: telemetry.upstream_call("TVmaze", "api.tvmaze.com", m, p, attempt),
                observe=self._observe)
        except guard.TooLarge as e:
            error = TvmazeReplyTooLarge(group, limit, what, declared=e.declared)
            telemetry.reply_too_large(error)
            raise error from None
        except guard.RedirectRefused as e:
            raise TvmazeRedirectRefused(e.status, f"TVmaze redirected the request to another host ({e.host}); "
                                                  f"it was not followed") from None
        except guard.UnreadableReply as e:
            raise TvmazeError(e.status, f"TVmaze's reply could not be read: {e.why}") from None
        except guard.TooManyRedirects as e:
            raise TvmazeRedirectRefused(e.status, f"TVmaze redirected the request more than {guard.MAX_REDIRECTS} "
                                                  f"times in a row; it was not followed") from None

    def _retry_delay(self, resp: httpx.Response, attempt: int) -> float:
        retry_after = resp.headers.get("Retry-After")
        try:
            delay = float(retry_after) if retry_after else self.retry_base_delay * attempt
        except ValueError:
            delay = self.retry_base_delay * attempt
        return min(delay, MAX_RETRY_WAIT)

    async def get(self, path: str, params: Optional[Dict[str, Any]] = None, *, missing_ok: bool = False,
                  group: str = "other", what: Optional[str] = None) -> Any:
        """The JSON answer of GET `path`. A 404 is None when `missing_ok` (a lookup that found nothing), else an
        error; 429 and 5xx are retried; anything else raises TvmazeError (status 0: the network). `group` ("episodes"
        or "other") picks the reply-size limit and `what` says in words which call this is (default: the path); a reply
        over the limit raises TvmazeReplyTooLarge."""
        attempt = 0
        while True:
            attempt += 1
            try:
                resp = await self._send(path, params, attempt, group, what)
            except httpx.TransportError as e:
                if attempt <= self.retries:
                    await self._sleep(self.retry_base_delay * attempt * 0.5)
                    continue
                raise TvmazeError(0, f"network error: {e}") from e
            if resp.status_code == 200:
                telemetry.reply_fine(f"TVmaze:{what or f'GET {path}'}")
                try:
                    return resp.json()
                except ValueError:
                    raise TvmazeError(200, "the answer is not JSON") from None
            if resp.status_code == 404 and missing_ok:
                return None
            if resp.status_code in (429, 500, 502, 503, 504) and attempt <= self.retries:
                delay = self._retry_delay(resp, attempt)
                logger.debug(f"TVmaze answered {resp.status_code} for {path}; waiting {delay:g}s")
                await self._sleep(delay)
                continue
            raise TvmazeError(resp.status_code, resp.text[:200])
