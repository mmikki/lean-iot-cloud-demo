#!/bin/sh
# Starts and stops the demo. FOR DEMONSTRATION ONLY: docs/production.md.
#   ./demo.sh up         build what is missing, start, and print how to sign in
#   ./demo.sh passwords  print the operators' passwords again
#   ./demo.sh local-edit [30]  a technician changes MODEL-0001's interval on site
#   ./demo.sh break DEMO-0002 sensor|modem|flood   a fault, for the health report
#   ./demo.sh repair DEMO-0002
#   ./demo.sh release 1.1.0 [--security-fix] [--broken]
#                        sign new firmware and give it to the cloud
#   ./demo.sh renew      new certificates for the broker and the worker, now: after a theft
#   ./demo.sh switch-ca  go over to the platform's second CA, for good: after a theft of the first one's key
#   ./demo.sh logs [part]
#   ./demo.sh images     build every image again, such as after an update
#   ./demo.sh down       stop; keys and data stay
#   ./demo.sh reset      stop, and delete every key and all data of the demo
# DEMO_PORT is the page's port, 8080. DEMO_NET is the first three numbers of
# the demo's own networks, 10.213.77: set another, for every command, if this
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

running() { compose exec -T "$1" true >/dev/null 2>&1; }

# podman-compose leaves them, and with them the addresses they were made with.
networks() { [ $engine != podman ] || podman network rm "${project}_inside" "${project}_site" "${project}_web" >/dev/null 2>&1 || true; }

publish() { compose --profile once run --rm --no-deps -T publish python -m demo.publish "$1"; }

renewer() { compose run --rm --no-deps -T renewer python3 /usr/local/lib/demo/renewer.py "$1"; }

# Those that are missing; with the word "all", every one again.
images() {
    build() { # name, folder, option
        [ "$again" = all ] || ! $engine image inspect "localhost/$1:dev" >/dev/null 2>&1 || return 0
        $engine build ${3:-} -t "localhost/$1:dev" "$2"
    }
    again=${1:-}
    build lean-iot-cloud-demo .
    for target in linux maker boards site-broker; do
        name=lean-iot-cloud-demo-$target; [ $target != linux ] || name=lean-iot-cloud-demo-device
        build $name device --target=$target
    done
}

case "${1:-}" in
images) images all ;;
up)
    warn
    images
    # Podman would run the two one-shot parts again as others' dependencies,
    # so they are started here and not by depends_on.
    compose --profile once run --rm --no-deps -T factory
    compose --profile once run --rm --no-deps -T maker
    renewer once        # before the broker: after months off, its certificate has expired
    compose up -d db || {
        echo "The database didn't start. If it was 'network create' that failed, ${DEMO_NET:-10.213.77}.0/24 is in" >&2
        echo "use on this computer. After an update, the network can be the old version's. For both:" >&2
        echo "  ./demo.sh down; DEMO_NET=10.213.99 ./demo.sh up" >&2
        exit 1
    }
    waits "The database" 60 compose exec -T db pg_isready -q -h 127.0.0.1 -U postgres -d demo
    compose --profile once run --rm --no-deps -T setup
    publish --cas
    words=$(passwords)      # before the parts start: nothing joins their network once they run
    compose up -d
    waits "Every part" 90 healthy
    printf '\n\nThe demo is at http://127.0.0.1:%s (this computer only). Sign in as:\n' "$port"
    printf '%s\n' "$words"
    ;;
passwords) passwords ;;
local-edit) compose exec -T model python device/model_device.py edit "${2:-30}" ;;
break | repair) compose exec -T devices python3 /usr/local/lib/demo/run_devices.py "$@" ;;
release)
    shift
    compose --profile once run --rm --no-deps -T maker release "$@"
    publish "$1"
    ;;
renew)
    renewer now
    echo "The broker takes it within two minutes, and the devices stay connected. A stolen key is good until the old"
    echo "certificate expires: at most 30 days after it was made."
    ;;
switch-ca)
    compose --profile once run --rm --no-deps -T factory python3 /usr/local/lib/demo/factory.py switch-ca
    renewer once
    # Now, and not when the broker reads its files again: it ends every connection, also the thief's. podman-compose doesn't
    # say when it fails, so look.
    was=; ! running emqx || was=running
    compose stop emqx worker >/dev/null
    if running emqx || running worker; then
        echo "NOT FINISHED: the broker or the worker didn't stop, and may still trust the first CA. Try again." >&2
        exit 1
    fi
    [ -n "$was" ] || { echo "The demo wasn't running. After ./demo.sh up, nothing of the cloud's trusts the first CA."; exit 0; }
    compose start emqx >/dev/null
    waits "The broker" 90 compose exec -T emqx /opt/emqx/bin/emqx ctl status
    compose start worker >/dev/null
    waits "The worker" 30 running worker
    publish --cas
    echo "The broker and the worker have certificates of the second CA, and trust no other. The devices come back by"
    echo "themselves, usually within a minute, and at the latest after about ten."
    echo "BUT THEY STILL TRUST THE FIRST CA: whoever has its key can pose as the cloud to them until an update takes it"
    echo "out of them. Make it now, with a new version, and roll it out on the page Firmware, which also says who still trusts it:"
    echo "  ./demo.sh release 2.0.0 --security-fix"
    echo "It reaches the boards only: docs/production.md, section 1."
    ;;
logs) shift; compose logs "$@" ;;
down) compose --profile once down; networks ;;
reset) compose --profile once down -v; networks ;;
*) sed -n '2,19s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac
