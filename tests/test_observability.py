"""Telemetry: request ids, metrics exposition, /api/system, log redaction."""

import json
import logging

import pytest
from httpx import AsyncClient, ASGITransport

from penguwatch.main import app
from penguwatch.observability import (
    JsonFormatter, Metrics, metrics, normalize_upstream_path, redact, render_prometheus, ContextFilter,
)
from tests.test_api import setup_test_app  # noqa: F401  (fixture)


def client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_request_id_generated_and_echoed(setup_test_app):
    async with client() as ac:
        res = await ac.get("/api/health")
        assert len(res.headers["x-request-id"]) >= 8
        assert res.headers["server-timing"].startswith("app;dur=")
        echoed = await ac.get("/api/health", headers={"X-Request-ID": "trace-abc.123"})
        assert echoed.headers["x-request-id"] == "trace-abc.123"
        hostile = await ac.get("/api/health", headers={"X-Request-ID": "bad id\twith spaces"})
        assert hostile.headers["x-request-id"] != "bad id\twith spaces"


@pytest.mark.asyncio
async def test_metrics_use_route_templates_not_raw_paths(setup_test_app):
    async with client() as ac:
        await ac.get("/api/shows/424242")  # 404
        await ac.get("/api/shows/777777")
        text = (await ac.get("/metrics")).text
    assert 'route="/api/shows/{show_id}"' in text
    assert "424242" not in text and "777777" not in text
    assert "# TYPE penguwatch_http_request_duration_seconds histogram" in text
    assert 'penguwatch_http_request_duration_seconds_bucket{route="/api/shows/{show_id}",le="+Inf"}' in text
    assert 'status="4xx"' in text
    assert "penguwatch_build_info{version=" in text
    assert "penguwatch_outbox_items{state=\"pending\"}" in text


@pytest.mark.asyncio
async def test_system_endpoint_shape(setup_test_app):
    metrics.record_sync_run("manual", 1_700_000_000.0, {"status": "success", "duration_s": 2.5, "mode": "delta", "pushed": 1})
    async with client() as ac:
        await ac.get("/api/stats")
        data = (await ac.get("/api/system")).json()
    assert data["version"] and data["uptime_seconds"] >= 0
    assert {"database", "sync", "http", "upstream", "logs", "security"} <= data.keys()
    assert data["sync"]["history"][0]["trigger"] == "manual"
    assert data["http"]["requests"] >= 1
    # metrics are process-wide and the endpoint lists only the 12 slowest routes, so check the
    # registry for the route and the endpoint for ordering
    assert any(r["route"] == "/api/stats" for r in metrics.route_summary())
    p95 = [r["p95_ms"] for r in data["http"]["routes"]]
    assert p95 == sorted(p95, reverse=True) and len(p95) <= 12
    assert data["security"]["origin_check"] is True


@pytest.mark.asyncio
async def test_readiness_probe(setup_test_app):
    async with client() as ac:
        res = await ac.get("/api/health/ready")
    assert res.status_code == 200 and res.json()["status"] == "ready"


def test_upstream_paths_are_normalised():
    assert normalize_upstream_path("/tv/12345/seasons") == "/tv/{id}/seasons"
    assert normalize_upstream_path("https://api.simkl.com/anime/987?x=1") == "/anime/{id}"
    assert normalize_upstream_path("/sync/activities") == "/sync/activities"


def test_upstream_summary_counts_errors():
    m = Metrics()
    m.observe_upstream("simkl", "/sync/activities", 200, 0.12)
    m.observe_upstream("simkl", "/sync/activities", 429, 0.05)
    m.observe_upstream("simkl", "/tv/1", 0, 0.5)
    s = m.upstream_summary()["simkl"]
    assert s["requests"] == 3 and s["errors"] == 2 and s["by_status"]["429"] == 1
    text = render_prometheus(m, [], "0.0.0")
    assert 'penguwatch_upstream_requests_total{service="simkl",endpoint="/tv/{id}",status="0"} 1' in text


def test_secrets_are_redacted_from_logs():
    line = "GET https://api.themoviedb.org/3/tv/1?api_key=abcdef0123456789&x=1 Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc"
    cleaned = redact(line)
    assert "abcdef0123456789" not in cleaned and "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "api_key=***" in cleaned and "x=1" in cleaned


def test_json_log_format_and_filter(caplog):
    rec = logging.LogRecord("penguwatch.test", logging.WARNING, __file__, 1, "token=%s used", ("supersecretvalue",), None)
    assert ContextFilter().filter(rec)
    out = json.loads(JsonFormatter().format(rec))
    assert out["level"] == "warning" and out["msg"] == "token=*** used" and "request_id" in out


@pytest.mark.asyncio
async def test_system_endpoint_reports_idle_backoff(setup_test_app):
    async with client() as ac:
        sync = (await ac.get("/api/system")).json()["sync"]
    assert isinstance(sync["idle"], bool)
    assert sync["effective_interval_minutes"] in (sync["interval_minutes"], max(sync["interval_minutes"], 180))
    assert sync["last_interaction_age_seconds"] >= 0


@pytest.mark.asyncio
async def test_aiosqlite_never_logs_a_statements_values(tmp_path):
    """At the debug level aiosqlite logs every statement with its parameters; the stored login tokens are parameters.
    configure_logging pins that logger (like httpx and httpcore) so even root at DEBUG leaves no such record."""
    from penguwatch.db.repository import DatabaseRepository
    from penguwatch.observability import configure_logging

    marker = "tok-MARKER-4f9a2c71"
    root = logging.getLogger()
    saved = (list(root.handlers), root.level, logging.getLogger("aiosqlite").level)
    seen = []

    class Collect(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    try:
        configure_logging()
        root.setLevel(logging.DEBUG)
        root.addHandler(Collect())
        repo = DatabaseRepository(str(tmp_path / "t.db"))
        await repo.initialize([])
        await repo.set_state("driver.simkl.access_token", marker)
        assert await repo.get_state("driver.simkl.access_token") == marker
        await repo.close()
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])
        logging.getLogger("aiosqlite").setLevel(saved[2])
    assert seen, "debug records from other loggers should still arrive (the test must be able to see logs)"
    assert not [m for m in seen if marker in m]
    assert logging.getLogger("aiosqlite").level == logging.WARNING or saved[2] == logging.WARNING


def test_redact_is_fast_on_a_long_run_of_letters():
    """A 64,000-character URL path used to take ~45 s in the third pattern (quadratic); now it is linear and capped."""
    import time
    for text in ("/" + "a" * 64_000, "/" + "a-1" * 30_000, "x-" * 50_000 + "api-ke"):
        start = time.perf_counter()
        redact(text)
        assert time.perf_counter() - start < 0.1


def test_redact_keeps_its_output_on_header_samples():
    assert redact("simkl-api-key: abcdef0123456789") == "simkl-api-key: ***"
    assert redact("X-Api-Key=abcdef0123456789xyz") == "X-Api-Key=***"
    assert redact('{"api-key": "abcdef0123456789"}') == '{"api-key": "***"}'
    assert redact("Authorization: Bearer abcdef0123456789") == "Authorization: Bearer ***"
    assert redact("short api-key: abc") == "short api-key: abc"


def test_redact_works_on_a_capped_length_only():
    secret = "api_key=hunter2hunter2"
    assert "hunter2" not in redact("a" * 100_000 + secret)
    assert redact("a " * 50_000 + secret).endswith(" api_key=***")
    assert len(redact("a" * 100_000)) < 20_000 and len(redact("a " * 100_000)) < 20_000
    assert redact("short " + secret) == "short api_key=***"


def _long_traceback() -> str:
    frames = "".join(f'  File "/app/src/penguwatch/x{i}.py", line {i}, in f{i}\n    await something_long_{i}(a, b, c)\n'
                     for i in range(300))
    return "Traceback (most recent call last):\n" + frames + "RuntimeError: THE REAL CAUSE token=abcdef0123456789"


def test_redact_keeps_the_end_of_a_long_traceback():
    """A long traceback keeps its first and its last lines: the last one names the exception, the cause."""
    tb = _long_traceback()
    assert len(tb) > 16_384
    out = redact(tb)
    assert out.startswith("Traceback (most recent call last):\n")
    assert out.endswith("RuntimeError: THE REAL CAUSE token=***")
    assert "characters cut]" in out and len(out) < 16_384 + 100
    assert 'line 0, in f0' in out and 'line 299, in f299' in out


def test_redact_never_keeps_part_of_a_credential_cut_in_the_middle():
    """Where the middle of a long text is dropped, a credential whose name is cut off would no longer be recognised:
    the kept pieces start and end where no credential can be (a space, a quote, an &)."""
    for shift in range(0, 40, 3):
        secret = "S3CRETVALUE" * 3
        tail = "x" * shift + " token=" + secret + " " + "y " * 4090  # the tail's cut lands in or near the secret
        head = "z " * 4090 + "Authorization: Bearer " + secret + "w" * shift  # so does the head's
        out = redact(head + "m" * 20_000 + tail)
        assert "S3CRET" not in out and "VALUE" not in out, shift


def test_redact_stays_linear_on_long_texts():
    import time
    for text in ("a" * 1_000_000, "a " * 500_000, "&" * 1_000_000, "x" * 500_000 + " " + "y" * 500_000):
        start = time.perf_counter()
        redact(text)
        assert time.perf_counter() - start < 0.2


def test_json_log_keeps_the_end_of_a_long_exception():
    import sys

    try:
        raise RuntimeError("THE REAL CAUSE " + "x " * 10_000 + "Bearer abcdef0123456789")
    except RuntimeError:
        rec = logging.LogRecord("penguwatch.t", logging.ERROR, __file__, 1, "boom", (), sys.exc_info())
    out = json.loads(JsonFormatter().format(rec))
    assert out["exc"].startswith("Traceback") and out["exc"].endswith("Bearer ***")


def test_text_log_redacts_the_traceback():
    """PENGUWATCH_LOG_FORMAT=text (the default): the message was redacted, the traceback after it was not."""
    import io
    from penguwatch.config import EnvOverrides
    from penguwatch.observability import configure_logging

    root = logging.getLogger()
    saved = (list(root.handlers), root.level)
    try:
        configure_logging(EnvOverrides(PENGUWATCH_LOG_FORMAT="text"))
        buf = io.StringIO()
        root.handlers[0].setStream(buf)
        lg = logging.getLogger("penguwatch.textlog")
        try:
            raise RuntimeError("GET https://api.example/x?client_id=abcdef0123456789 Authorization: Bearer abcdef0123456789")
        except RuntimeError:
            lg.exception("failed with Bearer abcdef0123456789")
        try:
            raise RuntimeError("a long one " + "x " * 10_000 + "THE CAUSE token=abcdef0123456789")
        except RuntimeError:
            lg.exception("long")
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])
    out = buf.getvalue()
    assert "failed with Bearer ***" in out
    assert "abcdef0123456789" not in out, out[-2000:]
    assert "client_id=***" in out and "Authorization: Bearer ***" in out
    assert "THE CAUSE token=***" in out


@pytest.mark.asyncio
async def test_request_log_line_cuts_a_long_path_and_escapes_control_characters(setup_test_app, caplog):
    import time
    caplog.set_level(logging.INFO, logger="penguwatch.http")
    async with client() as ac:
        start = time.perf_counter()
        await ac.get("/" + "a" * 64_000)
        assert time.perf_counter() - start < 1.0
        await ac.get("/api/x%0A2026-11-27 12:00:00,000 [ERROR] penguwatch.security [-]: FORGED%0D%1b[31m")
    lines = [r.getMessage() for r in caplog.records if r.name == "penguwatch.http"]
    long_line = next(m for m in lines if "aaaa" in m)
    assert len(long_line) < 300 and "[cut]" in long_line
    forged = next(m for m in lines if "FORGED" in m)
    assert "\n" not in forged and "\r" not in forged and "\x1b" not in forged
    assert "\\x0a2026-11-27" in forged and "\\x0d" in forged and "\\x1b" in forged
    out = JsonFormatter().format(next(r for r in caplog.records if "FORGED" in r.getMessage()))
    assert "\\\\x0a" in out  # escaped by us, then JSON-encoded: no raw newline either way
