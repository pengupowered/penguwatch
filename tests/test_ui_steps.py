"""The browser test's step files keep the rules of tests/ui/kit/guards.mjs: no helper declared twice, none that lib.mjs or the kit
already has. Needs node only (no browser). That a file is named after a panel or dialog that exists is checked in each browser run,
and the rules themselves are tested in the kit's own repository."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent / "ui"
pytestmark = pytest.mark.skipif(os.environ.get("PENGUWATCH_UI_SMOKE") != "1" or not shutil.which("node"),
                                reason="run scripts/test-ui.sh, or set PENGUWATCH_UI_SMOKE=1 with node")


def test_the_step_files_keep_the_rules(tmp_path):
    def guards(steps: Path) -> subprocess.CompletedProcess:
        return subprocess.run(["node", str(UI / "kit" / "guards.mjs"), str(steps), str(UI / "lib.mjs")], capture_output=True, text=True)
    run = guards(UI / "steps")
    assert run.returncode == 0, run.stderr
    (tmp_path / "core.mjs").write_text("const goTab = 1;\nconst waitText = 2;\n", encoding="utf-8")  # (they are really asked)
    run = guards(tmp_path)
    assert run.returncode == 1 and "goTab" in run.stderr and "waitText" in run.stderr
