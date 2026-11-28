"""penguwatch.memory: usage against the container's cap, read from the cgroup files, and the numbers /api/system,
/metrics and OpenTelemetry give from it."""

import pytest

from penguwatch import memory


def _cgroup(tmp_path, *, current="97882112", stat="anon 50000000\nfile 60000000\ninactive_file 10000000\n",
            maximum="1610612736", peak="112529408"):
    d = tmp_path / f"cgroup{len(list(tmp_path.glob('cgroup*')))}"
    d.mkdir()
    for name, text in (("memory.current", current), ("memory.stat", stat), ("memory.max", maximum), ("memory.peak", peak)):
        if text is not None:
            (d / name).write_text(text + "\n")
    return d


def _status(tmp_path, kb=34567):
    p = tmp_path / "status"
    p.write_text(f"Name:\tpython\nVmRSS:\t   {kb} kB\nThreads:\t4\n")
    return p


def test_a_container_with_a_cap(tmp_path):
    got = memory.read(_cgroup(tmp_path), _status(tmp_path))
    assert got == {"used_bytes": 97882112 - 10000000, "limit_bytes": 1610612736, "peak_bytes": 112529408, "source": "cgroup"}


def test_usage_is_current_minus_inactive_file_not_current(tmp_path):
    """What `podman stats` shows: the page cache the kernel drops first is not the app's memory."""
    got = memory.read(_cgroup(tmp_path, current="100000000", stat="inactive_file 40000000\n"), _status(tmp_path))
    assert got["used_bytes"] == 60_000_000


def test_no_cap_is_none(tmp_path):
    got = memory.read(_cgroup(tmp_path, maximum="max"), _status(tmp_path))
    assert got["limit_bytes"] is None and got["source"] == "cgroup" and got["used_bytes"] == 87882112


def test_a_cap_the_kernel_writes_as_a_huge_number_is_no_cap(tmp_path):
    assert memory.read(_cgroup(tmp_path, maximum=str(2 ** 63 - 4096)), _status(tmp_path))["limit_bytes"] is None
    assert memory.read(_cgroup(tmp_path, maximum="0"), _status(tmp_path))["limit_bytes"] is None


def test_a_kernel_without_memory_peak(tmp_path):
    got = memory.read(_cgroup(tmp_path, peak=None), _status(tmp_path))
    assert got["peak_bytes"] is None and got["limit_bytes"] == 1610612736


def test_missing_stat_counts_no_cache_and_junk_in_it_too(tmp_path):
    assert memory.read(_cgroup(tmp_path, stat=None), _status(tmp_path))["used_bytes"] == 97882112
    assert memory.read(_cgroup(tmp_path, stat="inactive_file lots\nbroken"), _status(tmp_path))["used_bytes"] == 97882112


def test_usage_never_goes_below_zero(tmp_path):
    assert memory.read(_cgroup(tmp_path, current="100", stat="inactive_file 5000\n"), _status(tmp_path))["used_bytes"] == 0


@pytest.mark.parametrize("current", [None, "", "max", "not a number", "-5"])
def test_without_a_readable_cgroup_it_is_the_process(tmp_path, current):
    got = memory.read(_cgroup(tmp_path, current=current), _status(tmp_path))
    assert got == {"used_bytes": 34567 * 1024, "limit_bytes": None, "peak_bytes": None, "source": "process"}


def test_no_cgroup_directory_at_all(tmp_path):
    got = memory.read(tmp_path / "nowhere", _status(tmp_path))
    assert got["source"] == "process" and got["used_bytes"] == 34567 * 1024


def test_an_unreadable_file_is_like_a_missing_one(tmp_path):
    d = _cgroup(tmp_path)
    (d / "memory.current").unlink()
    (d / "memory.current").mkdir()  # reading a directory raises OSError
    assert memory.read(d, _status(tmp_path))["source"] == "process"


def test_nothing_readable_is_zero_not_an_error(tmp_path):
    got = memory.read(tmp_path / "nowhere", tmp_path / "no-status")
    assert got == {"used_bytes": 0, "limit_bytes": None, "peak_bytes": None, "source": "process"}


def test_this_machine_gives_a_plausible_answer():
    got = memory.read()
    assert got["source"] in ("cgroup", "process") and got["used_bytes"] > 0


# --- the API, /metrics and OpenTelemetry ------------------------------------------------------------------------------

@pytest.fixture
def capped(monkeypatch):
    monkeypatch.setattr(memory, "read", lambda *a, **k: {"used_bytes": 93_000_000, "limit_bytes": 1610612736,
                                                         "peak_bytes": 107_000_000, "source": "cgroup"})


@pytest.mark.asyncio
async def test_the_system_api_has_memory_and_keeps_rss_bytes(container, capped):
    from httpx import ASGITransport, AsyncClient
    from penguwatch.main import app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        body = (await ac.get("/api/system")).json()
    assert body["memory"] == {"used_bytes": 93_000_000, "limit_bytes": 1610612736, "peak_bytes": 107_000_000, "source": "cgroup"}
    assert isinstance(body["rss_bytes"], int)


@pytest.mark.asyncio
async def test_metrics_has_the_cap_and_the_usage_next_to_resident_memory(container, capped):
    from httpx import ASGITransport, AsyncClient
    from penguwatch.main import app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        text = (await ac.get("/metrics")).text
    assert "penguwatch_process_resident_memory_bytes " in text
    assert "penguwatch_container_memory_limit_bytes 1610612736" in text
    assert "penguwatch_container_memory_used_bytes 93000000" in text


@pytest.mark.asyncio
async def test_metrics_leaves_the_limit_out_without_a_cap_and_the_usage_out_of_a_container(container, monkeypatch):
    from httpx import ASGITransport, AsyncClient
    from penguwatch.main import app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        monkeypatch.setattr(memory, "read", lambda *a, **k: {"used_bytes": 5, "limit_bytes": None, "peak_bytes": None,
                                                             "source": "cgroup"})
        text = (await ac.get("/metrics")).text
        assert "penguwatch_container_memory_used_bytes 5" in text and "penguwatch_container_memory_limit_bytes" not in text
        monkeypatch.setattr(memory, "read", lambda *a, **k: {"used_bytes": 5, "limit_bytes": None, "peak_bytes": None,
                                                             "source": "process"})
        text = (await ac.get("/metrics")).text
    assert "penguwatch_container_memory" not in text


def test_the_opentelemetry_observers_skip_what_is_not_there(monkeypatch):
    from penguwatch import telemetry
    monkeypatch.setattr(memory, "read", lambda *a, **k: {"used_bytes": 7, "limit_bytes": 99, "peak_bytes": None,
                                                         "source": "cgroup"})
    assert [o.value for o in telemetry._container_used(None)] == [7] and [o.value for o in telemetry._container_limit(None)] == [99]
    monkeypatch.setattr(memory, "read", lambda *a, **k: {"used_bytes": 7, "limit_bytes": None, "peak_bytes": None,
                                                         "source": "cgroup"})
    assert [o.value for o in telemetry._container_used(None)] == [7] and telemetry._container_limit(None) == []
    monkeypatch.setattr(memory, "read", lambda *a, **k: {"used_bytes": 7, "limit_bytes": None, "peak_bytes": None,
                                                         "source": "process"})
    assert telemetry._container_used(None) == [] and telemetry._container_limit(None) == []
