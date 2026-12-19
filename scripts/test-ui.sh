#!/usr/bin/env bash
# Builds the UI test image (Dockerfile.ui: PenguWatch's Python setup on top of the UI test runner image built by
# tests/ui/runner/build.sh, which has Chromium, Firefox, Node, puppeteer-core, ESLint, all pinned) and runs the browser
# tests in a locked-down throwaway container. Nothing is installed on the host. Extra args go to pytest.
#   scripts/test-ui.sh                   every UI test file
#   scripts/test-ui.sh --quick           the small ones only, in seconds: logic, lint, step-file guards (no browser)
#   scripts/test-ui.sh -k lint -x        pytest arguments
#   scripts/test-ui.sh --command <cmd...>  run this command in the container instead of pytest
# PENGUWATCH_JUNIT_DIR=<dir> (CI): pytest also writes <dir>/ui.xml; the one writable mount.
# The browser runs go side by side with pytest-xdist; PENGUWATCH_UI_WORKERS, PENGUWATCH_TEST_CPUS, PENGUWATCH_TEST_MEMORY and
# PENGUWATCH_TEST_TIMEOUT change how many, and the container's limits: tests/ui/kit/limits.sh.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# A run whose containers dump core fails (scripts/lib-crash-check.sh).
. "$ROOT/scripts/lib-crash-check.sh"
crash_check_begin
BASE="${UI_RUNNER_BASE:-localhost/ui-test-runner:1}"

. "$ROOT/tests/ui/kit/limits.sh"
files=(tests/test_ui_smoke.py tests/test_ui_lint.py tests/test_ui_logic.py tests/test_ui_steps.py tests/test_ui_kit.py)
most=
if [ "${1:-}" = "--quick" ]; then  # while working; a merge needs the whole suite
    shift
    files=("${files[@]:1}")
    most=1
fi
ui_limits PENGUWATCH $most  # sets workers, pytest_args and container_args
# One browser run may take 600 s (test_ui_smoke.py), so the hang guard allows 660 here.
cmd=(python -m pytest -q -p no:cacheprovider -o faulthandler_timeout=660 "${pytest_args[@]}" "${files[@]}")
mounts=()
if [ "${1:-}" = "--command" ]; then
    shift
    cmd=("$@")
    set --
elif [ -n "${PENGUWATCH_JUNIT_DIR:-}" ]; then
    mounts=(-v "$PENGUWATCH_JUNIT_DIR:/junit:rw")
    cmd+=(--junitxml=/junit/ui.xml -o junit_family=xunit1)
fi

if ! podman image exists "$BASE"; then
    echo "base image $BASE is missing: run tests/ui/runner/build.sh first" >&2
    exit 1
fi

# The only step with network access (pip, for the hash-locked Python test requirements).
# Run by id, not by a tag, so two runs at once never test each other's code. The image is tagged per work tree and the
# work tree's previous image is removed after the build (scripts/lib-test-image.sh): no dangling images are left.
. "$ROOT/scripts/lib-test-image.sh"
build_test_image penguwatch-ui-test "$ROOT" Dockerfile.ui --build-arg "BASE=$BASE"

# container_args: the throwaway container has no network, a read-only root, no capabilities and caps on memory, CPU and processes
# (each flag is explained in tests/ui/kit/limits.sh). TEST_CPU_ARGS: a low CPU weight, the live apps on the host come first.
crash_check_run podman run "${container_args[@]}" "${TEST_CPU_ARGS[@]}" "${mounts[@]}" "$built" "${cmd[@]}" "$@"
