"""How much memory the app uses, and how close that is to the container's cap.

In a container the numbers come from the container's own cgroup (cgroup v2: the files under /sys/fs/cgroup are the
container's, not the host's):

  memory.current   what the container holds, page cache included
  memory.stat      its `inactive_file` line: cache the kernel drops first. Usage is memory.current minus it, which is what
                   `podman stats` and `docker stats` show
  memory.max       the cap ("max": none)
  memory.peak      the highest memory.current so far (kernel 5.19 and later; absent before)

Outside a container, or where those files cannot be read, usage is the process's resident memory (VmRSS) and there is no
cap. Pure reads, no caching: the files are tiny and the readers run once per request or sample.
"""

from pathlib import Path
from typing import Any, Dict, Optional

CGROUP_DIR = Path("/sys/fs/cgroup")
PROC_STATUS = Path("/proc/self/status")
NO_CAP = 1 << 60  # a cap this high is "none" (the kernel's own unlimited is a number near 2**63 on some setups)


def _int(path: Path) -> Optional[int]:
    """The integer in a one-value cgroup file; None when it is missing, unreadable or not a number ("max" too)."""
    try:
        text = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return int(text) if text.isdigit() else None


def _stat(path: Path, key: str) -> int:
    """One line of a flat-keyed file (memory.stat) as an integer; 0 when the file or the key is missing."""
    try:
        with open(path, encoding="ascii") as f:
            for line in f:
                name, _, value = line.partition(" ")
                if name == key and value.strip().isdigit():
                    return int(value)
    except (OSError, UnicodeDecodeError):
        pass
    return 0


def rss_bytes(status: Path = PROC_STATUS) -> int:
    """The process's resident memory; 0 when /proc cannot be read."""
    try:
        with open(status, encoding="ascii") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def read(cgroup: Path = CGROUP_DIR, status: Path = PROC_STATUS) -> Dict[str, Any]:
    """{used_bytes, limit_bytes (None: no cap), peak_bytes (None: unknown), source: "cgroup" | "process"}."""
    current = _int(cgroup / "memory.current")
    if current is None:
        return {"used_bytes": rss_bytes(status), "limit_bytes": None, "peak_bytes": None, "source": "process"}
    limit = _int(cgroup / "memory.max")
    return {"used_bytes": max(0, current - _stat(cgroup / "memory.stat", "inactive_file")),
            "limit_bytes": limit if limit is not None and 0 < limit < NO_CAP else None,
            "peak_bytes": _int(cgroup / "memory.peak"), "source": "cgroup"}
