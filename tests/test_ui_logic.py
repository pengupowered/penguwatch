"""The dashboard's logic tests (tests/ui/logic/*.test.mjs): themes, the effect engine, the Settings draft and the page's copies
of server rules, in plain Node with a small stand-in for the page. No browser and no packages, so they take seconds;
docs/development.md, "Which kind of UI test". Run by scripts/test-ui.sh (also with --quick); skipped without Node 22."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from penguwatch.settings.schema import build_schema
from penguwatch.web.themes import page_list

LOGIC = Path(__file__).resolve().parent / "ui" / "logic"


def node_version() -> tuple[int, int]:
    if not shutil.which("node"):
        return (0, 0)
    found = re.match(r"v(\d+)\.(\d+)", subprocess.run(["node", "--version"], capture_output=True, text=True).stdout)
    return (int(found[1]), int(found[2])) if found else (0, 0)


pytestmark = pytest.mark.skipif(node_version() < (22, 15), reason="needs Node 22.15 or newer (scripts/test-ui.sh)")


def test_the_dashboard_logic(tmp_path):
    # what the server really sends, so the tests cannot drift from it: the themes of <html data-looks> and GET /api/settings/schema
    looks, schema = tmp_path / "looks.json", tmp_path / "schema.json"
    looks.write_text(json.dumps(page_list("test")), encoding="utf-8")
    schema.write_text(json.dumps(build_schema()), encoding="utf-8")
    files = sorted(str(f) for f in LOGIC.glob("*.test.mjs"))
    assert files
    run = subprocess.run(["node", "--test", "--test-reporter=spec", *files],
                         env={**os.environ, "PENGUWATCH_LOOKS": str(looks), "PENGUWATCH_SCHEMA": str(schema)},
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stdout[-8000:] + run.stderr[-2000:]
    ran = re.search(r"tests (\d+)", run.stdout)
    assert ran and int(ran[1]) >= len(files), run.stdout
