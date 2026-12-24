#!/bin/sh
# Starts and stops the demo. FOR DEMONSTRATION ONLY: docs/production.md.
#   ./demo.sh up         build what is missing, start, and print how to sign in
#   ./demo.sh passwords  print the operators' passwords again
#   ./demo.sh local-edit [30]  a technician changes MODEL-0001's interval on site
#   ./demo.sh logs [part]
#   ./demo.sh down       stop; keys and data stay
#   ./demo.sh reset      stop, and delete every key and all data of the demo
# DEMO_PORT is the page's port, 8080. DEMO_NET is the first three numbers of
# the demo's own network, 10.213.77: set another, for every command, if this
# computer uses that one.
set -eu
cd "$(dirname "$0")"
port=${DEMO_PORT:-8080}
project=${DEMO_PROJECT:-lean-iot-cloud-demo}      # another name is another installation

if command -v podman >/dev/null; then
    engine=podman
    if command -v podman-compose >/dev/null; then compose() { podman-compose -p "$project" "$@"; }
    elif [ -d .tools ]; then compose() { PYTHONPATH=.tools python3 -m podman_compose -p "$project" "$@"; }
    else
        echo "podman-compose is missing. Install it, or put a copy in .tools/ with:" >&2
        echo "  mkdir .tools && podman run --rm -v \"\$PWD/.tools:/t:Z\" docker.io/library/python:3.13-slim pip install --target /t podman-compose==1.6.0" >&2
        exit 1
    fi
else
    engine=docker
    compose() { docker compose -p "$project" "$@"; }
fi

warn() {
    cat <<'W'
======================================================================
 FOR DEMONSTRATION ONLY. Don't run this in production.
 It isn't designed, sized, priced or licensed for a real fleet.
 EMQX is under the Business Source License: one node is free for use
 inside your organisation. A cluster, a hosted service, or a product
 you sell needs a commercial licence. Read docs/production.md first.
======================================================================
W
}

healthy() { python3 -c "import urllib.request as u; u.urlopen('http://127.0.0.1:$port/api/v1/health', timeout=2)"; }

waits() {
    what=$1 left=$2; shift 2
    until "$@" >/dev/null 2>&1; do
        left=$((left - 1)); [ $left -gt 0 ] || { echo "$what isn't ready: ./demo.sh logs" >&2; exit 1; }
        sleep 1
    done
}

passwords() {
    compose --profile once run --rm --no-deps -T setup python db/setup.py --operators 2>/dev/null
}

# podman-compose leaves them, and with them the addresses they were made with.
networks() { [ $engine != podman ] || podman network rm "${project}_inside" "${project}_web" >/dev/null 2>&1 || true; }

case "${1:-}" in
up)
    warn
    for i in lean-iot-cloud-demo:.  lean-iot-cloud-demo-device:device; do
        $engine image inspect "localhost/${i%%:*}:dev" >/dev/null 2>&1 || $engine build -t "localhost/${i%%:*}:dev" "${i#*:}"
    done
    # Podman would run the two one-shot parts again as others' dependencies,
    # so they are started here and not by depends_on.
    compose --profile once run --rm --no-deps -T factory
    compose up -d db || {
        echo "The database didn't start. If it was 'network create' that failed, ${DEMO_NET:-10.213.77}.0/24 is in" >&2
        echo "use on this computer. After an update, the network can be the old version's. For both:" >&2
        echo "  ./demo.sh down; DEMO_NET=10.213.99 ./demo.sh up" >&2
        exit 1
    }
    waits "The database" 60 compose exec -T db pg_isready -q -h 127.0.0.1 -U postgres -d demo
    compose --profile once run --rm --no-deps -T setup
    words=$(passwords)      # before the parts start: nothing joins their network once they run
    compose up -d
    waits "Every part" 90 healthy
    printf '\n\nThe demo is at http://127.0.0.1:%s (this computer only). Sign in as:\n' "$port"
    printf '%s\n' "$words"
    ;;
passwords) passwords ;;
local-edit) compose exec -T model python device/model_device.py edit "${2:-30}" ;;
logs) shift; compose logs "$@" ;;
down) compose --profile once down; networks ;;
reset) compose --profile once down -v; networks ;;
*) sed -n '2,12s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac
