#!/bin/sh
# The checks, the same here and in CI. Run on the host, with Podman.
#   scripts/check.sh            lint and tests, as each pull request gets
#   scripts/check.sh lint       ruff on the Python code, sh -n on the scripts
#   scripts/check.sh tests      ./test.sh: every test, in an installation of its own
#   scripts/check.sh scenarios  the client's own configuration scenarios, with
#                               the state in PostgreSQL. Slow: nightly in CI
set -eu
cd "$(dirname "$0")/.."
python=docker.io/library/python:3.13-slim

step_lint() {
    for f in *.sh scripts/*.sh experiments/*.sh tools/*.sh; do sh -n "$f"; done
    podman run --rm -v "$PWD:/work:ro,z" -w /work $python \
        sh -c 'pip install -q --root-user-action=ignore --disable-pip-version-check ruff==0.15.0 && ruff check --no-cache .'
}

step_tests() {
    if ! command -v podman-compose >/dev/null && [ ! -d .tools ]; then
        mkdir .tools
        podman run --rm -v "$PWD/.tools:/t:z" $python \
            pip install -q --root-user-action=ignore --disable-pip-version-check --target /t podman-compose==1.6.0
    fi
    ./test.sh
}

step_scenarios() { experiments/poc.sh; }

for s in ${*:-lint tests}; do
    case "$s" in lint | tests | scenarios) ;; *) echo "unknown step $s" >&2; exit 2 ;; esac
    echo "== $s"
    "step_$s"
done
