# Sourced by scripts/test.sh, scripts/test-ui.sh, scripts/test-container.sh and scripts/deploy.sh. Builds a test image so that each run
# leaves no orphan behind.
#
# Every build re-points a tag and orphans the image it pointed to (a "dangling" image: a few hundred MB of layers per
# source change, for ever). So the tag is per work tree (this checkout's path), not shared by all of them, the image
# carries a label with the image's name and the same key (penguwatch.test-tree=<name>.<key>), and after a successful
# build that name's previous images of this work tree are removed. Only images with exactly this label are touched, so
# a build in another work tree running at the same time is never affected, and the three scripts' images of one work
# tree (penguwatch-test, penguwatch-ui-test, penguwatch-ci) never remove each other. The name is in the label's value
# because podman 4.9 does not AND two label filters. An image still used by a container refuses to go ("in use"): that error is ignored. Layers shared with
# the new image stay, so the layer cache works as before.
#
# The image also records the work tree's path (penguwatch.test-root). A work tree that has been deleted can never
# build again to remove its own image, so each build also removes the test images whose recorded work tree no longer
# exists. Images built before that label existed are left alone (nothing says where they came from).
#
# build_test_image <name> <root> <dockerfile> [extra build args...]  sets $built to the new image id.
build_test_image() {
    local name="$1" root="$2" dockerfile="$3" key iid id new gone
    shift 3
    key="$(printf %s "$root" | sha1sum | cut -c1-12)"
    iid="$(mktemp)"
    podman build -q --iidfile "$iid" --label "penguwatch.test-tree=$name.$key" --label "penguwatch.test-root=$root" "$@" \
        -f "$root/$dockerfile" -t "localhost/$name:$key" "$root" >/dev/null
    built="$(cat "$iid")"; rm -f "$iid"
    new="${built#sha256:}"
    for id in $(podman images --filter "label=penguwatch.test-tree=$name.$key" --format '{{.ID}}' --no-trunc 2>/dev/null); do
        [ "${id#sha256:}" = "$new" ] || podman rmi "$id" >/dev/null 2>&1 || true
    done
    # Images of deleted work trees (only absolute paths under the home directory; anything else is left alone)
    podman images --filter "label=penguwatch.test-root" \
        --format '{{.ID}} {{index .Labels "penguwatch.test-root"}}' --no-trunc 2>/dev/null |
    while read -r id gone; do
        case "$gone" in "$HOME"/*) ;; *) continue ;; esac
        [ -d "$gone" ] || podman rmi "$id" >/dev/null 2>&1 || true
    done
}

# A multi-stage build (Dockerfile: build -> wheel -> runtime) also keeps each builder stage's last image, untagged and
# with no label (--label reaches only the final image), and nothing builds on it, so it is an orphan from the start and
# removing the final image never removes it. So each builder stage is built first on its own (--target), through
# build_test_image: its plain image becomes the parent of that labelled, tagged one (localhost/<name>-<stage>:<key>), the
# main build then takes the stage from the cache, and the next build (or the stale-tree sweep) removes the old stage
# images with the rest.
# build_test_stages <name> <root> <dockerfile> "<stage> ..." [extra build args...]  (builder stages only, in order)
build_test_stages() {
    local name="$1" root="$2" dockerfile="$3" stages="$4" stage
    shift 4
    for stage in $stages; do
        build_test_image "$name-$stage" "$root" "$dockerfile" --target "$stage" "$@" || return 1
    done
}

# Test containers yield the CPU to everything else on the host (the live apps, the network monitor) when the machine
# is busy, and run at full speed when it is not: a low CPU weight, not a cap. 256 shares = cgroup cpu.weight ~10 (the
# default is 100). Override with PENGUWATCH_TEST_CPU_SHARES.
TEST_CPU_ARGS=(--cpu-shares "${PENGUWATCH_TEST_CPU_SHARES:-256}")
