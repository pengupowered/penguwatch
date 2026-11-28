"""Notification events, de-duplication and delivery formats."""

from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
import respx

from penguwatch.config import OptimizerConfig
from penguwatch.models import Show, ServiceConfig, ShowStatus
from penguwatch import notify
from penguwatch.notify import Event, Notifier, build_events, deliver_new
from penguwatch.optimizer.engine import SubscriptionOptimizer


@pytest.fixture(autouse=True)
def unguarded_transport(monkeypatch):
    """respx mocks by URL; the guard (tests/test_settings_webhooks.py) rewrites the URL to the resolved address."""
    monkeypatch.setattr(notify, "GuardedTransport", lambda: httpx.AsyncHTTPTransport())


@pytest.fixture
async def env(make_repo):
    renew_in_2 = date.today() + timedelta(days=2)
    repo = await make_repo("n.db", [
        ServiceConfig(id="idle", name="Idle+", monthly_cost=8.0, is_active=True, renewal_date=renew_in_2.isoformat()),
        ServiceConfig(id="live", name="Live+", monthly_cost=10.0, is_active=True),
    ])
    return repo, SubscriptionOptimizer(repository=repo, config=OptimizerConfig())


@pytest.mark.asyncio
async def test_renewal_and_airing_today_events(env):
    repo, opt = env
    await repo.upsert_show(Show(title="Gathering Dust", service_id="idle", status=ShowStatus.PLANTOWATCH,
                                total_episodes=4, aired_episodes=4, watched_episodes=0))
    await repo.upsert_show(Show(title="Weekly Thing", service_id="live", status=ShowStatus.WATCHING,
                                total_episodes=10, aired_episodes=5, watched_episodes=5,
                                next_episode_air_date=date.today().isoformat(), next_episode_season=2, next_episode_number=6,
                                next_episode_title="The Reveal"))
    events = {e.key.split(":")[0]: e for e in await build_events(repo, opt)}
    assert "Idle+ renews in 2 day(s)" == events["renewal"].title and events["renewal"].priority == 4
    assert events["air"].title == "New today: Weekly Thing S02E06"
    assert "The Reveal" in events["air"].message


@pytest.mark.asyncio
@respx.mock
async def test_each_event_is_delivered_once(env):
    repo, _ = env
    route = respx.post("https://ntfy.example/topic").mock(return_value=httpx.Response(200))
    notifier = Notifier("https://ntfy.example/topic", "ntfy")
    events = [Event(key="a", title="One", message="m1", priority=4, tags=["x", "y"]), Event(key="b", title="Two", message="m2")]
    assert await deliver_new(repo, notifier, events) == 2
    assert await deliver_new(repo, notifier, events) == 0  # already sent
    assert route.call_count == 2
    req = route.calls[0].request
    assert req.headers["Title"] == "One" and req.headers["Priority"] == "4" and req.headers["Tags"] == "x,y"
    assert req.content == b"m1"


@pytest.mark.asyncio
@respx.mock
async def test_failed_delivery_is_retried_next_time(env):
    repo, _ = env
    respx.post("https://hook.example/h").mock(return_value=httpx.Response(500))
    notifier = Notifier("https://hook.example/h", "webhook")
    ev = [Event(key="k", title="T", message="M")]
    assert await deliver_new(repo, notifier, ev) == 0
    respx.post("https://hook.example/h").mock(return_value=httpx.Response(200, json={}))
    assert await deliver_new(repo, notifier, ev) == 1
    assert respx.calls.last.request.headers["content-type"] == "application/json"


def test_not_enabled_without_http_url():
    assert not Notifier("").enabled and not Notifier("ntfy.sh/topic").enabled
    assert Notifier("https://ntfy.sh/topic").enabled


def _stacked_gzip(megabytes: int) -> bytes:
    import gzip
    import zlib
    c = zlib.compressobj(9, zlib.DEFLATED, 31)
    inner = b"".join(c.compress(b"\0" * (1 << 20)) for _ in range(megabytes)) + c.flush()
    return gzip.compress(inner, 9)


class _RawStream(httpx.AsyncByteStream):
    """The bytes as a socket delivers them (httpx's `content=` would inflate a Content-Encoding body while building the
    response, before the client under test sees a byte)."""

    def __init__(self, data: bytes):
        self.data = data

    async def __aiter__(self):
        yield self.data


@pytest.mark.asyncio
async def test_a_stacked_gzip_reply_is_never_inflated_and_the_status_is_reported():
    """S2: a few KB of `Content-Encoding: gzip, gzip` inflated to GBs in the old client and killed the container."""
    import tracemalloc
    body = _stacked_gzip(400)  # ~400 MB when inflated; a few hundred bytes on the wire
    assert len(body) < 4_000
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["accept_encoding"] = request.headers.get("accept-encoding")
        return httpx.Response(200, headers={"content-encoding": "gzip, gzip"}, stream=_RawStream(body))

    tracemalloc.start()
    try:
        await Notifier("https://ntfy.example/topic", transport=httpx.MockTransport(handler)).send(
            Event(key="t", title="t", message="m"))
        peak = tracemalloc.get_traced_memory()[1]
        failing = Notifier("https://hook.example/h", "webhook", transport=httpx.MockTransport(
            lambda r: httpx.Response(503, headers={"content-encoding": "gzip, gzip"}, stream=_RawStream(body))))
        with pytest.raises(httpx.HTTPStatusError) as err:
            await failing.send(Event(key="t", title="t", message="m"))
        peak = max(peak, tracemalloc.get_traced_memory()[1])
    finally:
        tracemalloc.stop()
    assert err.value.response.status_code == 503  # the status is still reported
    assert peak < 20_000_000, peak
    assert seen["accept_encoding"] == "identity"


@pytest.mark.asyncio
async def test_a_receiver_that_never_finishes_answering_is_cut_off_by_one_deadline():
    import asyncio
    import time

    class Stalling(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            await asyncio.sleep(30)  # per-read timeouts alone would never fire here

    notifier = Notifier("https://ntfy.example/topic", timeout=0.2, transport=Stalling())
    start = time.perf_counter()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(notifier.send(Event(key="t", title="t", message="m")), 5)
    assert time.perf_counter() - start < 2  # our deadline (0.2 s), not the test's 5 s
