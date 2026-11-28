"""What the SIMKL and TVmaze clients do with an answer: follow a redirect only to the same host (never sending the app id
anywhere else), and read the body only up to a limit that counts decompressed bytes. respx only: no network."""

import gzip
import json

import httpx
import pytest
import respx

from penguwatch.drivers.guard import MAX_REDIRECTS, TooLargeReply
from penguwatch.drivers.simkl.client import (
    REPLY_GROUPS, SIMKL_BASE_URL, SimklClient, SimklError, SimklRedirectRefused, SimklReplyTooLarge,
)
from penguwatch.drivers.tvmaze.client import BASE_URL, TvmazeClient, TvmazeError, TvmazeRedirectRefused, TvmazeReplyTooLarge
from penguwatch.observability import metrics


@pytest.fixture(autouse=True)
def no_network():
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
        metrics.too_large.clear()
        yield mock
        metrics.too_large.clear()


@pytest.fixture
async def simkl():
    client = SimklClient(client_id="cid-secret", access_token="tok")
    client.retry_base_delay = 0
    yield client
    await client.aclose()


@pytest.fixture
async def tvmaze():
    client = TvmazeClient(app_version="9", retry_base_delay=0)
    yield client
    await client.aclose()


class RawStream(httpx.AsyncByteStream):
    """Bytes as a socket delivers them, 64 KB at a time, with no decoding (respx's `content=` would decode a
    Content-Encoding body while building the response, before the guard sees a byte)."""

    def __init__(self, data: bytes):
        self.data = data

    async def __aiter__(self):
        for i in range(0, len(self.data), 65536):
            yield self.data[i:i + 65536]


def coded(data: bytes, coding: str, status: int = 200, **headers) -> httpx.Response:
    return httpx.Response(status, headers={"Content-Encoding": coding, **headers}, stream=RawStream(data))


def body(n: int, shape: str = "dict") -> bytes:
    """A JSON body of exactly n bytes."""
    return (b'{"k":"' + b"x" * (n - 8) + b'"}') if shape == "dict" else (b'["' + b"x" * (n - 4) + b'"]')


# --- redirects ----------------------------------------------------------------------------------------------------

async def test_tvmaze_follows_a_redirect_on_the_same_host(tvmaze, no_network):
    """TVmaze's /lookup answers with a redirect to the show: it keeps working, and carries no query it did not have."""
    no_network.get(f"{BASE_URL}/lookup/shows", params={"imdb": "tt1"}).respond(
        302, headers={"Location": "https://api.tvmaze.com/shows/361"})
    shown = no_network.get(f"{BASE_URL}/shows/361").respond(json={"id": 361, "name": "SNL"})
    assert await tvmaze.get("/lookup/shows", {"imdb": "tt1"}) == {"id": 361, "name": "SNL"}
    assert dict(shown.calls.last.request.url.params) == {}


async def test_a_relative_location_is_the_same_host(tvmaze, no_network):
    no_network.get(f"{BASE_URL}/lookup/shows").respond(302, headers={"Location": "/shows/5"})
    no_network.get(f"{BASE_URL}/shows/5").respond(json={"id": 5})
    assert await tvmaze.get("/lookup/shows", {"imdb": "tt1"}) == {"id": 5}


async def test_tvmaze_refuses_a_redirect_to_another_host_and_never_calls_it(tvmaze, no_network):
    no_network.get(f"{BASE_URL}/lookup/shows").respond(
        302, headers={"Location": "https://evil.example/collect?key=abc"})
    evil = no_network.route(host="evil.example").respond(200, json={})
    with pytest.raises(TvmazeRedirectRefused) as e:
        await tvmaze.get("/lookup/shows", {"imdb": "tt1"})
    assert isinstance(e.value, TvmazeError) and "evil.example" in str(e.value)
    assert "collect" not in str(e.value) and "abc" not in str(e.value) and "tt1" not in str(e.value)
    assert evil.call_count == 0


async def test_simkl_refuses_a_redirect_to_another_host_and_never_sends_the_app_id_there(simkl, no_network):
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").respond(
        302, headers={"Location": "https://evil.example/steal?client_id=cid-secret"})
    evil = no_network.route(host="evil.example").respond(200, json={})
    with pytest.raises(SimklRedirectRefused) as e:
        await simkl.get_activities()
    assert isinstance(e.value, SimklError) and "evil.example" in str(e.value)
    assert "cid-secret" not in str(e.value) and "steal" not in str(e.value) and "client_id" not in str(e.value)
    assert evil.call_count == 0


@pytest.mark.parametrize("location", ["http://api.simkl.com/x", "https://api.simkl.com:8443/x",
                                      "https://api.simkl.com.evil.example/x", "https://other.simkl.com/x"])
async def test_a_redirect_must_keep_scheme_host_and_port(simkl, no_network, location):
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").respond(302, headers={"Location": location})
    other = no_network.route(host__regex=r"^(?!api\.simkl\.com$).*").respond(200, json={})
    with pytest.raises(SimklRedirectRefused):
        await simkl.get_activities()
    assert other.call_count == 0


async def test_simkl_follows_a_same_host_redirect_with_its_headers_and_reports_each_hop(simkl, no_network):
    seen = []
    simkl.on_request = lambda service, path, status, seconds: seen.append((path, status))
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").respond(302, headers={"Location": "/sync/activities2"})
    second = no_network.get(f"{SIMKL_BASE_URL}/sync/activities2").respond(json={"all": "x"})
    assert await simkl.get_activities() == {"all": "x"}
    assert second.calls.last.request.headers["simkl-api-key"] == "cid-secret"
    assert seen == [("/sync/activities", 302), ("/sync/activities2", 200)]


async def test_a_redirect_loop_stops_after_three(simkl, no_network):
    route = no_network.get(f"{SIMKL_BASE_URL}/sync/activities").respond(302, headers={"Location": "/sync/activities"})
    with pytest.raises(SimklRedirectRefused) as e:
        await simkl.get_activities()
    assert route.call_count == MAX_REDIRECTS + 1 == 4  # the request and the three redirects it was allowed to follow
    assert "more than 3" in str(e.value)


async def test_three_redirects_in_a_row_are_followed(tvmaze, no_network):
    no_network.get(f"{BASE_URL}/a").respond(302, headers={"Location": "/b"})
    no_network.get(f"{BASE_URL}/b").respond(301, headers={"Location": "/c"})
    no_network.get(f"{BASE_URL}/c").respond(307, headers={"Location": "/d"})
    no_network.get(f"{BASE_URL}/d").respond(json={"ok": True})
    assert await tvmaze.get("/a") == {"ok": True}


async def test_a_redirect_that_turns_a_post_into_a_get_sends_no_body(simkl, no_network):
    no_network.post(f"{SIMKL_BASE_URL}/sync/history").respond(303, headers={"Location": "/sync/done"})
    done = no_network.get(f"{SIMKL_BASE_URL}/sync/done").respond(json={"ok": 1})
    assert await simkl.add_to_history({"movies": []}) == {"ok": 1}
    assert done.calls.last.request.content == b""


# --- size: each group has its own limit ---------------------------------------------------------------------------

LIMIT = 1000

CALLS = {  # group -> (a call of that group, its path, the shape of a body it takes)
    "library": (lambda c: c.get_all_items("anime"), "/sync/all-items/anime", "dict"),
    "ratings": (lambda c: c.get_ratings("shows"), "/sync/ratings/shows", "dict"),
    "episodes": (lambda c: c.get_episodes("tv", 5), "/tv/episodes/5", "list"),
    "other": (lambda c: c.get_activities(), "/sync/activities", "dict"),
}


def limit_only(client: SimklClient, group: str, limit: int = LIMIT) -> None:
    client.reply_limit = lambda g: limit if g == group else 10 * limit


@pytest.mark.parametrize("group", CALLS)
async def test_a_reply_just_under_the_limit_is_read_and_just_over_is_refused(simkl, no_network, group):
    call, path, shape = CALLS[group]
    limit_only(simkl, group)
    route = no_network.get(f"{SIMKL_BASE_URL}{path}")
    route.respond(content=body(LIMIT, shape))
    assert await call(simkl)  # exactly at the limit fits
    route.respond(content=body(LIMIT + 1, shape))
    with pytest.raises(SimklReplyTooLarge) as e:
        await call(simkl)
    assert isinstance(e.value, TooLargeReply) and isinstance(e.value, SimklError)
    assert (e.value.group, e.value.limit_bytes) == (group, LIMIT)
    assert e.value.setting == f"simkl.{REPLY_GROUPS[group][0]}"
    assert "1000 bytes" in str(e.value) and "http" not in str(e.value) and "cid" not in str(e.value)


@pytest.mark.parametrize("group,call,path", [
    ("discovery", lambda c: c.lookup_by_id(imdb="tt1"), "/search/id"),
])
async def test_discovery_over_the_limit_is_empty_this_time_and_recorded(simkl, no_network, group, call, path):
    limit_only(simkl, group)
    route = no_network.get(f"{SIMKL_BASE_URL}{path}")
    route.respond(content=b'[{"a":1}]')
    assert await call(simkl)
    route.respond(content=body(LIMIT + 1, "list"))
    assert await call(simkl) == []
    (record,) = metrics.too_large_list()
    assert record["group"] == group and record["limit_bytes"] == LIMIT and record["setting_label"]
    route.respond(content=b'[{"a":1}]')
    assert await call(simkl)
    assert metrics.too_large_list() == []  # it worked again: the entry is gone


async def test_trending_tries_the_next_smaller_list_when_one_is_too_large(simkl, no_network):
    limit_only(simkl, "discovery")
    base = "https://data.simkl.in/discover/trending/tv"
    big = no_network.get(f"{base}/week_500.json").respond(content=body(LIMIT + 1, "list"))
    small = no_network.get(f"{base}/week_100.json").respond(content=b'[{"title":"a"}]')
    assert await simkl.get_trending("tv", "week", size=500) == [{"title": "a"}]
    assert big.call_count == 1 and small.call_count == 1


async def test_each_group_reads_its_own_limit(simkl, no_network):
    simkl.reply_limit = {"library": 5000, "other": 100}.get
    no_network.get(f"{SIMKL_BASE_URL}/sync/all-items/anime").respond(content=body(4000))
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").respond(content=body(4000))
    assert await simkl.get_all_items("anime")
    with pytest.raises(SimklReplyTooLarge):
        await simkl.get_activities()


async def test_a_gzip_reply_is_counted_after_decompression(simkl, no_network):
    """A few hundred compressed bytes that inflate past the limit are refused; the same compressed form under it is read."""
    limit_only(simkl, "other", 5000)
    packed = gzip.compress(body(100_000))
    assert len(packed) < 1000
    route = no_network.get(f"{SIMKL_BASE_URL}/sync/activities")
    route.mock(return_value=coded(packed, "gzip"))
    with pytest.raises(SimklReplyTooLarge):
        await simkl.get_activities()
    route.mock(return_value=coded(gzip.compress(body(4000)), "gzip"))
    assert await simkl.get_activities()


class Exploding(httpx.AsyncByteStream):
    async def __aiter__(self):
        raise AssertionError("the body of an answer that declared itself too large was read")
        yield b""  # pragma: no cover


async def test_a_content_length_over_the_limit_is_refused_without_reading(simkl, no_network):
    limit_only(simkl, "other")
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").mock(return_value=httpx.Response(
        200, headers={"Content-Length": str(LIMIT + 1)}, stream=Exploding()))
    with pytest.raises(SimklReplyTooLarge) as e:
        await simkl.get_activities()
    assert "says the reply is over" in str(e.value)


class Endless(httpx.AsyncByteStream):
    def __init__(self):
        self.chunks = 0

    async def __aiter__(self):
        while True:
            self.chunks += 1
            yield b"e" * 1024


async def test_an_error_body_is_read_with_a_small_cap(simkl, no_network):
    stream = Endless()
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").mock(return_value=httpx.Response(500, stream=stream))
    with pytest.raises(SimklError) as e:
        await simkl._request("GET", "/sync/activities", retries=0)
    assert e.value.status_code == 500 and len(e.value.message) <= 300
    assert stream.chunks <= 6  # 4 KB cap, not an endless body


async def test_an_error_answer_still_reads_as_before(simkl, no_network):
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").respond(403, content=b'{"error":"insufficient_scope"}')
    from penguwatch.drivers.simkl.client import SimklScopeError
    with pytest.raises(SimklScopeError):
        await simkl.get_activities()


async def test_a_reply_over_the_limit_is_not_retried(simkl, no_network):
    limit_only(simkl, "other")
    route = no_network.get(f"{SIMKL_BASE_URL}/sync/activities").respond(content=body(LIMIT + 1))
    with pytest.raises(SimklReplyTooLarge):
        await simkl._request("GET", "/sync/activities", retries=3)
    assert route.call_count == 1


# --- TVmaze sizes -------------------------------------------------------------------------------------------------

async def test_tvmaze_episode_lists_have_their_own_limit_and_other_calls_a_fixed_one(tvmaze, no_network):
    tvmaze.reply_limit = lambda group: LIMIT if group == "episodes" else 10 * LIMIT
    route = no_network.get(f"{BASE_URL}/shows/1/episodes")
    route.respond(content=body(LIMIT, "list"))
    assert await tvmaze.get("/shows/1/episodes", group="episodes")
    route.respond(content=body(LIMIT + 1, "list"))
    with pytest.raises(TvmazeReplyTooLarge) as e:
        await tvmaze.get("/shows/1/episodes", group="episodes", what="episode list of TVmaze title 1")
    assert (e.value.group, e.value.limit_bytes) == ("episodes", LIMIT)
    assert e.value.setting == "tvmaze.max_episode_list_reply_mb" and isinstance(e.value, TvmazeError)
    no_network.get(f"{BASE_URL}/shows/2").respond(content=body(LIMIT + 1))
    assert await tvmaze.get("/shows/2")  # the "other" group's limit is 10 times that here


async def test_tvmaze_gzip_and_content_length(tvmaze, no_network):
    tvmaze.reply_limit = lambda group: 5000
    no_network.get(f"{BASE_URL}/shows/1/episodes").mock(return_value=coded(gzip.compress(body(100_000, "list")), "gzip"))
    with pytest.raises(TvmazeReplyTooLarge):
        await tvmaze.get("/shows/1/episodes", group="episodes")
    no_network.get(f"{BASE_URL}/shows/3/episodes").mock(return_value=httpx.Response(
        200, headers={"Content-Length": "6000"}, stream=Exploding()))
    with pytest.raises(TvmazeReplyTooLarge):
        await tvmaze.get("/shows/3/episodes", group="episodes")


def test_the_error_text_of_a_refusal_has_no_address(simkl):
    e = SimklReplyTooLarge("library", 128 * 1024 * 1024, "library list of anime, status completed")
    assert str(e) == "SIMKL: library list of anime, status completed: the reply is over the 128 MB limit"
    assert json.dumps(str(e)).count("http") == 0


# --- decompression is bounded (the review's I1) ---------------------------------------------------------------------

def zeros_gzipped(megabytes: int, layers: int = 1) -> bytes:
    """`megabytes` MB of zeros, gzipped (and again for each extra layer), built a piece at a time."""
    import zlib

    def pack(chunks):
        c = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
        out = [c.compress(piece) for piece in chunks]
        out.append(c.flush())
        return b"".join(out)
    data = pack(b"\0" * (1 << 20) for _ in range(megabytes))
    for _ in range(layers - 1):
        data = pack([data])
    return data


async def test_stacked_content_codings_are_refused_before_anything_is_inflated(simkl, no_network):
    limit_only(simkl, "other")
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").mock(return_value=coded(zeros_gzipped(50, layers=2), "gzip, gzip"))
    with pytest.raises(SimklError) as e:
        await simkl.get_activities()
    assert not isinstance(e.value, SimklReplyTooLarge) and "more than once" in str(e.value)  # not remembered as too large
    assert metrics.too_large_list() == []


@pytest.mark.parametrize("coding", ["br", "zstd", "gzip, deflate"])
async def test_a_coding_that_is_not_gzip_or_deflate_is_refused(tvmaze, no_network, coding):
    no_network.get(f"{BASE_URL}/shows/1").mock(return_value=coded(b"xx", coding))
    with pytest.raises(TvmazeError) as e:
        await tvmaze.get("/shows/1")
    assert "could not be read" in str(e.value)


async def test_a_gzip_bomb_never_holds_much_more_than_the_limit(simkl, no_network):
    """150 MB of zeros in about 150 KB: refused, with memory near the 1 MB limit (httpx would inflate it whole)."""
    import tracemalloc
    simkl.reply_limit = lambda group: 1 << 20
    bomb = zeros_gzipped(150)
    assert len(bomb) < 400_000
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").mock(return_value=coded(bomb, "gzip"))
    tracemalloc.start()
    try:
        with pytest.raises(SimklReplyTooLarge):
            await simkl.get_activities()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 6 * (1 << 20), peak


async def test_an_error_body_that_inflates_is_capped_after_inflation(simkl, no_network):
    import tracemalloc
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").mock(
        return_value=coded(zeros_gzipped(100), "gzip", status=500))
    tracemalloc.start()
    try:
        with pytest.raises(SimklError) as e:
            await simkl._request("GET", "/sync/activities", retries=0)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert e.value.status_code == 500 and peak < 1 << 20


async def test_a_deflate_reply_and_a_broken_gzip_reply(simkl, no_network):
    import zlib
    limit_only(simkl, "other", 5000)
    route = no_network.get(f"{SIMKL_BASE_URL}/sync/activities")
    route.mock(return_value=coded(zlib.compress(body(2000)), "deflate"))
    assert await simkl.get_activities()
    raw = zlib.compressobj(wbits=-zlib.MAX_WBITS)  # deflate without the zlib header, as some servers send it
    route.mock(return_value=coded(raw.compress(body(2000)) + raw.flush(), "deflate"))
    assert await simkl.get_activities()
    route.mock(return_value=coded(b"not gzip at all", "gzip"))
    with pytest.raises(SimklError) as e:
        await simkl.get_activities()
    assert "not valid compressed data" in str(e.value)


async def test_content_length_of_a_coded_body_is_not_compared_with_the_limit(simkl, no_network):
    """On the wire it is the compressed size: a gzip body whose Content-Length is over the limit but whose inflated size is
    under it is read."""
    limit_only(simkl, "other", 1000)
    packed = gzip.compress(bytes(range(256)) * 2 + body(300))
    route = no_network.get(f"{SIMKL_BASE_URL}/sync/activities")
    route.mock(return_value=coded(packed, "gzip", **{"Content-Length": "5000"}))
    assert await simkl.get_activities() == {}  # read, not refused (the body is not JSON: decoded as {})


async def test_a_location_with_userinfo_is_refused(simkl, no_network):
    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").respond(
        302, headers={"Location": "https://user:pw@api.simkl.com/x"})
    with pytest.raises(SimklRedirectRefused):
        await simkl.get_activities()


# --- one deadline for a whole exchange (S7) ------------------------------------------------------------------------

async def _drip_server():
    import asyncio

    async def drip(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n")
        try:
            while True:  # one byte every 0.1 s: each read is well inside the client's own 0.3 s timeout
                writer.write(b" ")
                await writer.drain()
                await asyncio.sleep(0.1)
        except Exception:
            pass

    return await asyncio.start_server(drip, "127.0.0.1", 0)


async def test_a_server_that_drips_bytes_is_cut_off_by_the_exchange_deadline(no_network):
    import asyncio
    import time
    from penguwatch.drivers import guard
    server = await _drip_server()
    port = server.sockets[0].getsockname()[1]
    no_network.route(host="127.0.0.1").pass_through()
    try:
        async with httpx.AsyncClient(timeout=0.3, follow_redirects=False) as http:
            assert guard.exchange_deadline(http, 0) == pytest.approx(0.9)
            start = time.perf_counter()
            with pytest.raises(httpx.ReadTimeout):  # a network error: what both drivers already retry and translate
                await asyncio.wait_for(guard.fetch(http, "GET", f"http://127.0.0.1:{port}/x", limit=1024, path="/x"), 10)
            assert time.perf_counter() - start < 3
    finally:
        server.close()


def test_the_deadline_grows_with_the_timeout_and_the_reply_limit():
    from penguwatch.drivers import guard
    http = httpx.AsyncClient(timeout=20)
    assert guard.exchange_deadline(http, 0) == 60
    assert guard.exchange_deadline(http, 16 * guard.MB) == 60 + 32


async def test_both_drivers_report_a_deadline_as_a_network_error(simkl, tvmaze, no_network, monkeypatch):
    import asyncio
    from penguwatch.drivers import guard
    monkeypatch.setattr(guard, "exchange_deadline", lambda http, limit: 0.2)

    async def stall(request):
        await asyncio.sleep(30)

    no_network.get(f"{SIMKL_BASE_URL}/sync/activities").mock(side_effect=stall)
    no_network.get(f"{BASE_URL}/shows/1").mock(side_effect=stall)
    with pytest.raises(SimklError) as e1:
        await simkl.get_activities()
    assert e1.value.status_code == 0 if hasattr(e1.value, "status_code") else True
    assert "network error" in str(e1.value)
    tvmaze.retries = 0
    with pytest.raises(TvmazeError) as e2:
        await tvmaze.get("/shows/1")
    assert "network error" in str(e2.value)
