#!/bin/sh
# Every test, against an installation of its own beside the demo's.
#   ./test.sh        all but the model's own scenarios (experiments/poc.sh)
#   KEEP=1 ./test.sh leaves the installation running, to look into
set -eu
cd "$(dirname "$0")"
export DEMO_PROJECT=lean-iot-cloud-test DEMO_PORT=18080 COMMAND_RETRY_S=1 NO_REPORT_S=5 BAN_SYNC_S=6   # over 5: httpx has closed the connection by then, so each looks the name up
out=build/test; rm -rf $out; mkdir -p $out/shots $out/pinned $out/state; chmod 777 $out/state $out/shots
p=$DEMO_PROJECT
# What the tests' container made by being first, demo.sh doesn't see as its own.
remove() {
    { podman rm -f -t 0 ${p}_tests; ./demo.sh reset; podman volume rm ${p}_ca ${p}_setup-secrets
      podman network rm ${p}_inside; } >/dev/null 2>&1 || true
}
clean() { [ -n "${KEEP:-}" ] || remove; }
trap clean EXIT; trap 'exit 1' INT TERM
remove
podman build -q -t localhost/lean-iot-cloud-demo:dev . >/dev/null
podman build -q -t localhost/lean-iot-cloud-demo-device:dev device >/dev/null
podman build -q -t localhost/lean-iot-cloud-demo-browser:dev tests >/dev/null 2>&1
podman run --rm localhost/lean-iot-cloud-demo-device:dev tar -C /usr/local/share/lean-c-iot-client -c . | tar -x -C $out/pinned
failed=0 pids= names=
# A test in the background, with its output in a file until it ends.
start() { name=$1; shift; "$@" > "$out/$name.log" 2>&1 & pids="$pids $!"; names="$names $name"; }
finish() {
    for name in $names; do
        set -- $pids; pid=$1; shift; pids=$*
        if wait "$pid"; then echo "passed  $name: $(tail -1 "$out/$name.log")"
        else failed=1; echo "FAILED  $name"; tail -40 "$out/$name.log"; fi
    done
    pids= names=
}
start experiments experiments/run.sh; finish      # with a broker and a database of its own
# The tests' groups all run in this one container. Ubuntu 24.04's Podman
# (4.9, as on GitHub's runners) answers name lookups late or not at all while
# containers join or leave a network, so none does while they run: this one
# joins before the demo's parts do. The tests themselves look nothing up:
# they stop and start parts, and are here to try the demo, not Podman.
podman network exists ${p}_inside || podman network create --internal ${p}_inside >/dev/null
podman run -d --init --name ${p}_tests --network ${p}_inside -v "$PWD:/work:ro,z" -v "$PWD/$out/pinned:/pinned:ro,z" \
    -v "$PWD/$out/state:/state:z" -v ${p}_ca:/run/ca:ro -v ${p}_setup-secrets:/run/setup:ro -w /work \
    -e PYTHONPATH=/work:/work/recon localhost/lean-iot-cloud-demo:dev sleep infinity >/dev/null
./demo.sh up > $out/up.log 2>&1 || { tail -20 $out/up.log; exit 1; }
# The parts' addresses, for the tests: again after each start, as they can change.
addresses() {
    hosts=$(podman inspect -f '{{.HostsPath}}' ${p}_tests)
    echo "127.0.0.1 localhost" > "$hosts"
    for part in web emqx db; do
        echo "$(podman inspect -f "{{(index .NetworkSettings.Networks \"${p}_inside\").IPAddress}}" ${p}_${part}_1) $part" >> "$hosts"
    done
}
: > "$(podman inspect -f '{{.ResolvConfPath}}' ${p}_tests)"      # a name that isn't there fails at once
addresses
py() { podman exec ${p}_tests python -m pytest -q -p no:cacheprovider -W ignore::pytest.PytestUnknownMarkWarning "$@"; }
start unit py tests/unit
for t in real_device registration_commands access untrusted configuration api; do start $t py "tests/system/test_$t.py"; done
finish

# The page, now that there is something to see on it.
start browser podman run --rm --network host -v ${p}_setup-secrets:/run/setup:ro -v "$PWD/tests/browser.py:/browser.py:ro,z" \
    -v "$PWD/$out/shots:/shots:z" -e DEMO_URL=http://127.0.0.1:$DEMO_PORT localhost/lean-iot-cloud-demo-browser:dev python3 /browser.py
start before_restart py tests/system/restart.py -m before
finish
podman kill ${p}_worker_1 >/dev/null; podman start ${p}_worker_1 >/dev/null
start worker_killed py tests/system/restart.py -m after; finish
podman stop -t 5 ${p}_db_1 >/dev/null
start database_stopped py tests/system/database_stopped.py; finish
podman start ${p}_db_1 >/dev/null; addresses
start database_restarted py tests/system/restart.py -m after; finish

# No name lookup of the worker or the web part is answered: they ask the
# tests' container, where something takes the questions and says nothing.
silent=$(podman inspect -f "{{(index .NetworkSettings.Networks \"${p}_inside\").IPAddress}}" ${p}_tests)
for part in worker web; do
    resolv=$(podman inspect -f '{{.ResolvConfPath}}' ${p}_${part}_1); cp "$resolv" $out/$part-resolv.conf
    printf 'search dns.podman\nnameserver %s\n' "$silent" > "$resolv"
done
start no_name_lookups py tests/system/no_name_lookups.py; finish
for part in worker web; do cat $out/$part-resolv.conf > "$(podman inspect -f '{{.ResolvConfPath}}' ${p}_${part}_1)"; done
start sign_in py tests/system/late_sign_in.py; finish

for part in web db worker emqx; do podman logs ${p}_${part}_1 > $out/$part-container.log 2>&1 || true; done
podman logs ${p}_worker_1 2>&1 | grep -A30 Traceback > $out/worker-errors.log || true
[ $failed = 0 ] && echo "All passed." || { echo "Logs: $out"; exit 1; }
