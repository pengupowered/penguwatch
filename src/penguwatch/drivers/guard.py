"""What every driver's HTTP client does with an answer before it believes it: follow a redirect only to the same host,
and read the body only up to a limit.

- Redirects. A client that follows redirects on its own sends its custom headers (a driver's API-key header) wherever the
  answer points; httpx drops only `Authorization` when the host changes. So clients here use `follow_redirects=False`
  and `fetch` follows a redirect itself, to the same scheme, host and port as the request that was just made (a
  relative Location is that host), at most MAX_REDIRECTS in a row. Anything else raises RedirectRefused, naming the
  target's host (never its path or query), and nothing is sent there.
- Size. The body is read as a stream of decompressed bytes and reading stops as soon as the running total passes the
  call's limit (TooLarge); a Content-Length that already says more is refused before the first byte is read (only for a
  body with no content coding: on the wire it is the compressed size). Inflating is done here, not by httpx: the raw bytes
  are read and inflated with a zlib object a bounded piece at a time (`max_length` = the room left), so memory stays near
  the limit however small the reply is; more than one content coding, or one that is not gzip or deflate, is refused. A body
  that is not a success (an error page) is read only up to ERROR_BODY_CAP bytes: it is quoted in an error text, not
  parsed.

The clients turn these exceptions into their own error types (each driver's error class, with a subclass that also derives
from `TooLargeReply`, so the sync code can tell "too large" apart without knowing the driver).
"""

import asyncio
import time
import zlib
from typing import Any, Callable, ContextManager, Dict, Optional

import httpx

MAX_REDIRECTS = 3
ERROR_BODY_CAP = 4096  # bytes of an error answer kept (the clients quote at most 300 characters of it)
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_DROPPED = {"content-encoding", "content-length", "transfer-encoding"}  # the body is already decoded and whole
_DEFAULT_PORTS = {"https": 443, "http": 80}

MB = 1024 * 1024


class RedirectRefused(Exception):
    """The answer redirects somewhere the request must not follow. `host` is the target's host only."""

    def __init__(self, host: str, status: int):
        super().__init__(f"redirect to {host}")
        self.host = host
        self.status = status


class TooManyRedirects(Exception):
    def __init__(self, status: int):
        super().__init__(f"more than {MAX_REDIRECTS} redirects in a row")
        self.status = status


class UnreadableReply(Exception):
    """The reply cannot be read safely: a content coding the guard does not inflate itself (more than one, or not gzip or
    deflate)."""

    def __init__(self, status: int, why: str):
        super().__init__(why)
        self.status = status
        self.why = why


class TooLarge(Exception):
    """The reply is over the limit: by its Content-Length (`declared`) or by the bytes read so far."""

    def __init__(self, limit: int, status: int, declared: bool = False):
        super().__init__(f"reply over {limit} bytes")
        self.limit = limit
        self.status = status
        self.declared = declared


class TooLargeReply:
    """Marks an error as 'the reply was over the limit'. Mixed into a client's error type. It is not itself an exception
    class: test for it with isinstance (an `except TooLargeReply` is a TypeError at the moment it would match). Carries the call's `group`
    (library, ratings, episodes, discovery, other), its `limit_bytes`, a safe description of the call (`what`: no URL,
    no query), the `service` and the setting that raises the limit (`setting`, dotted; `setting_label`)."""

    service: str
    group: str
    limit_bytes: int
    what: str
    setting: Optional[str]
    setting_label: Optional[str]

    @property
    def key(self) -> str:
        return f"{self.service}:{self.what}"


def fmt_limit(n: int) -> str:
    """128 MB, 1.5 MB, 2 KB: the limit as a person reads it."""
    if n >= MB:
        return f"{n / MB:g} MB"
    return f"{n / 1024:g} KB" if n >= 1024 else f"{n} bytes"


def _origin(url: httpx.URL):
    return (url.scheme, (url.host or "").lower(), url.port or _DEFAULT_PORTS.get(url.scheme))


def same_host(request_url: httpx.URL, target: httpx.URL) -> bool:
    """Same scheme, host and port, and https (a redirect never takes a request off an encrypted connection), and no
    userinfo (httpx would turn it into Basic auth that replaces the bearer token)."""
    return target.scheme == "https" and not target.userinfo and _origin(request_url) == _origin(target)


class _Inflater:
    """gzip or deflate, inflated by us a bounded piece at a time: `feed(data, room)` returns at most `room` bytes and
    keeps the rest of the input in `pending`, so memory never holds more than `room` of inflated data (httpx's own
    decoders inflate a whole chunk at once, and stacked codings multiply that)."""

    def __init__(self, coding: str):
        self.deflate = coding == "deflate"
        self.d = zlib.decompressobj(zlib.MAX_WBITS if self.deflate else 16 + zlib.MAX_WBITS)
        self.first = True
        self.pending = b""

    def feed(self, data: bytes, room: int) -> bytes:
        """Inflates from `data` (or what is pending when data is empty); at most `room` bytes come out."""
        if data:
            self.pending = data
        buf, self.pending = self.pending, b""
        try:
            out = self.d.decompress(buf, room)
        except zlib.error:
            if not (self.deflate and self.first):
                raise
            self.d = zlib.decompressobj(-zlib.MAX_WBITS)  # a deflate body without the zlib header
            out = self.d.decompress(buf, room)
        self.first = False
        self.pending = self.d.unconsumed_tail
        return out


def _coding(resp: httpx.Response) -> Optional[str]:
    """The one content coding of the answer (gzip or deflate), None for none; UnreadableReply for anything else."""
    codings = [c.strip().lower() for c in resp.headers.get_list("content-encoding", split_commas=True)]
    codings = [c for c in codings if c and c != "identity"]
    if not codings:
        return None
    if len(codings) > 1:
        raise UnreadableReply(resp.status_code, "the reply is compressed more than once")
    if codings[0] not in ("gzip", "x-gzip", "deflate"):
        raise UnreadableReply(resp.status_code, f"the reply uses a compression this app does not read ({codings[0][:20]})")
    return "deflate" if codings[0] == "deflate" else "gzip"


async def _once(data: bytes):
    yield data


async def _one(http: httpx.AsyncClient, request: httpx.Request, limit: int) -> httpx.Response:
    """Sends one request and reads its answer, within `limit` for a success and ERROR_BODY_CAP for anything else.
    Both caps hold for the DECOMPRESSED bytes, and memory stays near the cap: the raw bytes are read and inflated here,
    never more than the room left at a time."""
    resp = await http.send(request, stream=True)
    try:
        ok = 200 <= resp.status_code < 300
        cap = limit if ok else ERROR_BODY_CAP
        # A response that was already read (only a test double can be: a transport streams) is plain bytes, already decoded
        pre_read = hasattr(resp, "_content")
        coding = None if pre_read else _coding(resp)
        declared = resp.headers.get("content-length")
        # Content-Length is the size on the wire: only a body without a coding can be judged by it
        if ok and coding is None and declared and declared.isdigit() and int(declared) > limit:
            raise TooLarge(limit, resp.status_code, declared=True)
        inflater = _Inflater(coding) if coding else None
        chunks, total, done = [], 0, False
        try:
            async for raw in (_once(resp.content) if pre_read else resp.aiter_raw()):
                data = raw
                while True:
                    room = cap - total + 1
                    if inflater is None:
                        piece, data = data[:room], data[room:]
                    else:
                        piece = inflater.feed(data, room)
                        data = inflater.pending
                    total += len(piece)
                    if total > cap:
                        if ok:
                            raise TooLarge(limit, resp.status_code)
                        chunks.append(piece[: len(piece) - (total - cap)])
                        done = True
                        break
                    chunks.append(piece)
                    if not data:
                        break
                if done:
                    break
        except zlib.error:
            raise UnreadableReply(resp.status_code, "the reply is not valid compressed data") from None
    finally:
        await resp.aclose()
    headers = [(k, v) for k, v in resp.headers.multi_items() if k.lower() not in _DROPPED]
    return httpx.Response(resp.status_code, headers=headers, content=b"".join(chunks), request=request)


def exchange_deadline(http: httpx.AsyncClient, limit: int) -> float:
    """Seconds one whole exchange (connect, send, read the body) may take: three times the client's own timeout (its
    longest phase), plus two seconds per MB the call may read, so a big episode list on a slow line still finishes."""
    t = http.timeout
    phases = [v for v in (t.connect, t.read, t.write, t.pool) if v is not None]
    return 3 * (max(phases) if phases else 30.0) + 2.0 * (limit / MB)


async def _one_within(http: httpx.AsyncClient, request: httpx.Request, limit: int) -> httpx.Response:
    """_one under one deadline for the whole exchange. httpx's timeouts are per phase and per read, so a server that
    sends a byte every few seconds would hold the caller (the sync, which holds the sync lock) for as long as it likes.
    The deadline surfaces as httpx.ReadTimeout, which both drivers already treat as a network error."""
    deadline = exchange_deadline(http, limit)
    try:
        async with asyncio.timeout(deadline):
            return await _one(http, request, limit)
    except TimeoutError:
        raise httpx.ReadTimeout(f"the exchange took longer than {deadline:.0f} s", request=request) from None


def _redirected(method: str, status: int, kwargs: Dict[str, Any]):
    """The method and body of the request that follows a redirect (httpx's rules: 303, and 301/302 of a POST, become
    a GET without a body; 307 and 308 repeat the request)."""
    if status == 303 and method != "HEAD" or status in (301, 302) and method == "POST":
        drop = {"json", "data", "content", "files"}
        kept = {k: v for k, v in kwargs.items() if k not in drop}
        headers = {k: v for k, v in (kept.get("headers") or {}).items() if k.lower() != "content-type"}
        return "GET", {**kept, "headers": headers}
    return method, kwargs


async def fetch(http: httpx.AsyncClient, method: str, url: str, *, limit: int, path: str,
                span: Optional[Callable[[str, str, int], ContextManager[Callable[[int], None]]]] = None,
                observe: Optional[Callable[[str, int, float], None]] = None, **kwargs: Any) -> httpx.Response:
    """The answer to `method url` (kwargs go to httpx: params, headers, json, data), its redirects followed under the
    rules above and its body read within `limit` bytes. `http` must not follow redirects itself.

    `span(method, path, hop)` gives a context manager yielding `done(status)` for each request made (one per hop;
    a telemetry span), `observe(path, status, seconds)` reports each (status 0: a network error, which is raised).
    `path` names the first request; later hops are named by their own path. Raises RedirectRefused, TooManyRedirects,
    TooLarge, and httpx's TransportError."""
    current = httpx.URL(url)
    first = current
    name = path
    for hop in range(MAX_REDIRECTS + 1):
        request = http.build_request(method, current, **kwargs)
        t0 = time.perf_counter()
        try:
            if span is None:
                resp = await _one_within(http, request, limit)
            else:
                with span(method, name, hop) as done:
                    resp = await _one_within(http, request, limit)
                    done(resp.status_code)
        except TooLarge as e:
            if observe:
                observe(name, e.status, time.perf_counter() - t0)
            raise
        except httpx.TransportError:
            if observe:
                observe(name, 0, time.perf_counter() - t0)
            raise
        if observe:
            observe(name, resp.status_code, time.perf_counter() - t0)
        location = resp.headers.get("location")
        if resp.status_code not in _REDIRECT_STATUSES or not location:
            return resp
        try:
            target = current.join(location)
        except (httpx.InvalidURL, ValueError):
            raise RedirectRefused("an address that cannot be read", resp.status_code) from None
        if not same_host(first, target):
            raise RedirectRefused(target.host or "an address with no host", resp.status_code)
        if hop == MAX_REDIRECTS:
            raise TooManyRedirects(resp.status_code)
        method, kwargs = _redirected(method, resp.status_code, kwargs)
        kwargs = {k: v for k, v in kwargs.items() if k != "params"}  # the Location carries its own query
        current, name = target, target.path
    raise AssertionError("unreachable")  # pragma: no cover
