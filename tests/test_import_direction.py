"""Which package may import which: the layering docs/architecture.md describes, as an explicit table.

Each row of ALLOWED lists the packages (or top-level modules) a layer may import, at module level or inside a
function. A layer not in the table (api, components, main, cli, settings, ...) is a top layer and may import
anything. EXCEPTIONS lists today's imports that break the table, each with its reason: it may only shrink. A new
violation fails the first test; an exception that no longer occurs fails the second, so the list is cleaned up
as the code is fixed.
"""

import ast
from pathlib import Path
from typing import Dict, Set, Tuple

SRC = Path(__file__).resolve().parent.parent / "src"

# layer -> the layers it may import (a layer is the first name below `penguwatch`: a package or a module)
ALLOWED: Dict[str, Set[str]] = {
    "clock": set(),
    "pace": set(),  # how aggressive the upkeep is: drivers and the engine both use it
    "release": set(),
    "textsearch": set(),
    "events": {"clock"},
    "models": {"clock", "release", "ratings"},
    "ratings": {"textsearch"},
    "catalog": {"models"},
    "servicematch": {"models"},
    "pick": {"models"},
    "interest": {"models", "ratings"},
    "library": {"clock", "models", "neutral", "ratings", "release", "textsearch"},
    # pure helpers over the neutral model that drivers and engine share (drivers: only drivers.base, its types)
    "neutral": {"drivers", "models", "ratings", "textsearch"},
    # a driver speaks the neutral model (drivers.base) and may use the shared leaf modules, nothing of the engine
    "drivers": {"clock", "models", "neutral", "pace", "release", "telemetry", "textsearch"},
    # the database layer does not reach up into the engine or the API
    "db": {"catalog", "clock", "config", "drivers", "events", "history", "insights", "interest", "models", "neutral",
           "ratings", "release", "servicematch", "textsearch"},
    "sync": {"activity", "background", "catalog", "clock", "components", "db", "drivers", "library", "models",
             "neutral", "observability", "pace", "ratings", "release", "telemetry", "textsearch"},
    "optimizer": {"clock", "components", "config", "db", "interest", "models"},
    # the metrics sampler reads the app's own state, never the web layer
    "telemetry": {"activity", "memory", "observability", "sync"},  # sync: only sync.summary (the sync facts)
    "webhooks": {"clock", "events", "observability", "telemetry"},
}

# (importing module, imported module): why it is allowed for now
EXCEPTIONS: Dict[Tuple[str, str], str] = {
    ("penguwatch.models", "penguwatch.drivers.base"): "the data model names the driver types (via ratings); drivers load their services lazily",
    ("penguwatch.ratings", "penguwatch.drivers"): "the rating sources read the driver registry",
    ("penguwatch.ratings", "penguwatch.drivers.base"): "the rating sources read the driver capabilities",
    ("penguwatch.library", "penguwatch.drivers.base"): "library rules take the neutral Title",
    ("penguwatch.db.storage", "penguwatch.components"): "the db component is a component",
    ("penguwatch.db.storage", "penguwatch.security"): "the db component reads the security profile",
    ("penguwatch.db.reports", "penguwatch.optimizer"): "the reports run the optimizer's pure pieces",
    ("penguwatch.db.reports", "penguwatch.optimizer.bundles"): "the reports run the optimizer's pure pieces",
    ("penguwatch.db.settings", "penguwatch.settings.document"): "the settings table stores the settings document",
    ("penguwatch.db.outbox", "penguwatch.sync"): "the outbox imports sync.ops inside a function",
    ("penguwatch.db.outbox", "penguwatch.sync.ops"): "the outbox stores sync ops",
}


def _modules() -> Dict[str, Path]:
    found = {}
    for path in (SRC / "penguwatch").rglob("*.py"):
        name = ".".join(path.relative_to(SRC).with_suffix("").parts)
        found[name[: -len(".__init__")] if name.endswith(".__init__") else name] = path
    return found


def layer(module: str) -> str:
    parts = module.split(".")
    return parts[1] if len(parts) > 1 else ""


def imports_of(module: str, tree: ast.AST, known) -> Set[str]:
    """The existing penguwatch modules `tree` imports (anywhere in it), as the longest module that exists."""
    wanted = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            wanted.add(node.module)
            wanted.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            wanted.update(a.name for a in node.names)
    out = set()
    for name in wanted:
        if not name.startswith("penguwatch"):
            continue
        while name and name not in known:
            name = name.rpartition(".")[0]
        if name and name != "penguwatch" and name != module:
            out.add(name)
    return out


def violations(table=ALLOWED) -> Set[Tuple[str, str]]:
    known = _modules()
    found = set()
    for module, path in known.items():
        allowed = table.get(layer(module))
        if allowed is None:
            continue
        for target in imports_of(module, ast.parse(path.read_text(encoding="utf-8")), known):
            if layer(target) != layer(module) and layer(target) not in allowed:
                found.add((module, target))
    return found


def test_no_new_import_breaks_the_layering():
    new = sorted(violations() - set(EXCEPTIONS))
    assert new == [], f"imports against the table in tests/test_import_direction.py (fix the import): {new}"


def test_every_listed_exception_still_exists():
    stale = sorted(set(EXCEPTIONS) - violations())
    assert stale == [], f"exceptions no longer needed (delete them from EXCEPTIONS): {stale}"


def test_the_check_sees_an_import_against_the_table():
    """The two tests above are only as good as the scan: a stricter table turns today's imports into violations."""
    strict = {**ALLOWED, "sync": set()}
    assert ("penguwatch.sync.engine", "penguwatch.db.repository") in violations(strict)
    assert ("penguwatch.sync.actions", "penguwatch.clock") in violations(strict)  # `from penguwatch import clock` counts


def test_the_neutral_helpers_take_only_the_neutral_types_from_the_drivers():
    """`neutral` may import the drivers layer only for drivers.base (the neutral model), never a driver."""
    known = _modules()
    drivers = {target for module, path in known.items() if layer(module) == "neutral"
               for target in imports_of(module, ast.parse(path.read_text(encoding="utf-8")), known)
               if layer(target) == "drivers"}
    assert drivers <= {"penguwatch.drivers.base"}, drivers
