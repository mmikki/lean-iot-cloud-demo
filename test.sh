#!/bin/sh
# Every test, against an installation of its own beside the demo's.
#   ./test.sh        all but the model's own scenarios (experiments/poc.sh)
#   KEEP=1 ./test.sh leaves the installation running, to look into
set -eu
cd "$(dirname "$0")"
export DEMO_PROJECT=lean-iot-cloud-test DEMO_PORT=18080 COMMAND_RETRY_S=1 NO_REPORT_S=5 TRAFFIC_MINUTE_S=1 BAN_SYNC_S=5 ORDER_RETRY_S=1 LOOK_S=2 CHECK_S=60 CERT_LOOK_S=2 ACT_MOST=100 CHANGE_EVERY_MS=60000 AWAY_S=10 SITE_WAIT_S=5 DEMO_NET=10.213.78
out=build/test; rm -rf $out; mkdir -p $out/shots $out/pinned $out/state; chmod 777 $out/state $out/shots
p=$DEMO_PROJECT
# What the tests' container made by being first, demo.sh doesn't see as its own.
remove() {
    { podman rm -f -t 0 ${p}_tests; ./demo.sh reset; podman volume rm ${p}_ca ${p}_second-ca ${p}_setup-secrets; } >/dev/null 2>&1 || true
}
clean() { [ -n "${KEEP:-}" ] || remove; }
trap clean EXIT; trap 'exit 1' INT TERM
remove
./demo.sh images > $out/images.log 2>&1 || { tail -20 $out/images.log; exit 1; }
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
# The tests' groups all run in this one container, on the demo's network
# before the demo's parts are. The network is as compose.yaml makes it.
podman network create --internal --disable-dns --subnet $DEMO_NET.0/25 --ip-range $DEMO_NET.64/26 ${p}_inside >/dev/null
podman network create --internal --disable-dns --subnet $DEMO_NET.128/25 --ip-range $DEMO_NET.192/26 ${p}_site >/dev/null
podman run -d --init --name ${p}_tests --network ${p}_inside --network ${p}_site --add-host broker.site.internal:$DEMO_NET.139 \
    --add-host db:$DEMO_NET.10 --add-host emqx:$DEMO_NET.11 --add-host web:$DEMO_NET.12 -v "$PWD:/work:ro,z" -v "$PWD/$out/pinned:/pinned:ro,z" \
    -v "$PWD/$out/state:/state:z" -v ${p}_ca:/run/ca:ro -v ${p}_second-ca:/run/second-ca:ro -v ${p}_setup-secrets:/run/setup:ro -w /work \
    -e PYTHONPATH=/work:/work/recon localhost/lean-iot-cloud-demo:dev sleep infinity >/dev/null
./demo.sh up > $out/up.log 2>&1 || { tail -20 $out/up.log; exit 1; }
# A volume without a name would stay behind after ./demo.sh reset: compose.yaml must name each that an image asks for.
# The tests start dozens of rollouts in one operator's name. Every other limit is the demo's own.
podman exec ${p}_db_1 psql -q -U postgres -d demo -c "UPDATE platform.sending_limit SET by_operator = 1000 WHERE what = 'rollout'"
unnamed=$(podman ps -aq --filter name="^${p}_" | xargs podman inspect --format '{{$c := .Name}}{{range .Mounts}}{{if eq .Type "volume"}}{{$c}} {{.Name}} {{.Destination}}{{"\n"}}{{end}}{{end}}' | grep -E ' [0-9a-f]{64} ' || true)
[ -z "$unnamed" ] || { echo "FAILED  volumes without a name:"; echo "$unnamed"; exit 1; }
py() { podman exec ${p}_tests python -m pytest -q -p no:cacheprovider -W ignore::pytest.PytestUnknownMarkWarning "$@"; }
start unit py tests/unit
releases() {
    ./demo.sh release 1.1.0 && ./demo.sh release 1.2.0 --broken && ./demo.sh release 1.3.0 --security-fix || return 1
    ./demo.sh release 1.1.0 | grep -q "was in the cloud already" || return 1
    # What mustn't work: an older version, one made otherwise, and no version.
    for wrong in "1.2.5" "1.1.0 --broken" "1.4" "../1.4.0"; do
        if ./demo.sh release $wrong; then echo "it took $wrong"; return 1; fi
    done
    echo "three releases, and four refused"
}
start releases releases
# A renewal while devices are connected, which the broker takes by itself within two minutes.
renewal() {
    py tests/system/renewal.py -m by_itself & holding=$!
    until [ -e $out/state/holding ]; do kill -0 $holding || return 1; sleep 0.5; done
    ./demo.sh renew && wait $holding
}
start renewal renewal
for t in names certificates health real_device emulated_device releases_listed update orders registration_commands sending access batches watch sites site_readings site_switch site restarts traffic untrusted configuration changes api; do start $t py "tests/system/test_$t.py"; done
finish

# The devices' faults: on two that the browser leaves alone.
faults() {
    for wrong in "break DEMO-0002" "break DEMO-0002 fire" "break FW-0001 sensor" "break ../ca sensor" "repair DEMO-9999"; do
        if ./demo.sh $wrong; then echo "it took $wrong"; return 1; fi
    done
    py tests/system/faults.py -m released || return 1
    { told a_noisy_modem ./demo.sh break DEMO-0001 modem && told a_flood ./demo.sh break DEMO-0001 flood; } & modem=$!
    { told a_broken_sensor ./demo.sh break DEMO-0002 sensor && told too_many_changes changed_by_others; } & sensor=$!
    wait $modem && wait $sensor || return 1
    told well_again repair_both
}
repair_both() { ./demo.sh repair DEMO-0001 && ./demo.sh repair DEMO-0002; }
# The device starts anew, and may take 20 changes at once again. Then somebody sends it more, past the worker and our own limit:
# here with the broker's command line, once the test has written them.
changed_by_others() {
    rm -f $out/state/changes; ./demo.sh repair DEMO-0002 || return 1
    { for try in $(seq 120); do
        if [ -e $out/state/changes ]; then podman exec ${p}_emqx_1 emqx eval "$(cat $out/state/changes)"; break; fi
        sleep 0.5
    done; } > $out/changed_by_others.log 2>&1 &
}
# The test, after the command: again if the first report came too soon to tell.
told() {
    test=$1; shift
    for try in 1 2 3 4 5 6; do
        "$@" || return 1
        code=0; py tests/system/faults.py -k $test || code=$?
        [ $code = 9 ] || return $code
    done
    echo "six reports, each too soon"; return 1
}
start faults faults
# The page, now that there is something to see on it.
browser() {
    podman run --rm --network host -v ${p}_setup-secrets:/run/setup:ro -v "$PWD/tests/browser.py:/browser.py:ro,z" \
        -v "$PWD/$out/shots:/shots:z" -e DEMO_URL=http://127.0.0.1:$DEMO_PORT localhost/lean-iot-cloud-demo-browser:dev python3 /browser.py "$@"
}
start browser browser
finish
# After the browser: its update must still be under way when the worker is killed.
start before_restart py tests/system/restart.py -m before; finish
podman kill ${p}_worker_1 >/dev/null; podman start ${p}_worker_1 >/dev/null
start worker_killed py tests/system/restart.py -m after -rP; start checks py tests/system/quiet.py -m before; finish
# A renewal that comes late, and then a good one. The broker is told to read the file now, not within two minutes.
renews() { "$@" && podman exec ${p}_emqx_1 emqx ctl pem_cache clean all; }
late() {
    podman run --rm --network none --user 10009:10009 --group-add 1000 --group-add 10001 --cap-drop ALL -v ${p}_platform-ca:/tls/ca:ro -v ${p}_broker-tls:/tls/broker \
        -v ${p}_worker-tls:/tls/worker -e CERT_DAYS=5 localhost/lean-iot-cloud-demo-device:dev python3 /usr/local/lib/demo/renewer.py now
}
late_renewal() {
    py tests/system/renewal.py -m before && renews late && py tests/system/renewal.py -m late &&
        renews ./demo.sh renew && py tests/system/renewal.py -m after
}
# Beside it the one that raises an alarm about the whole fleet: that stops every rollout, and here none is under way.
start late_renewal late_renewal; start quiet py tests/system/test_quiet.py; finish
# The whole fleet is held with one switch, by the tests alone: it stops every device of the demo. Without the worker nobody tells
# them, and they are refused. So nothing may end their connections in the next minute, see old_message below: the site's steps
# after it leave them alone, and take longer.
fleet() {
    py tests/system/fleet.py -m together && browser fleet || return 1
    podman stop -t 5 ${p}_worker_1 || return 1
    code=0; py tests/system/fleet.py -m no_worker || code=$?
    podman start ${p}_worker_1 && [ $code = 0 ] && py tests/system/fleet.py -m worker_back
}
start fleet fleet; finish
# The link of the site is cut, and its store started again meanwhile.
store_cut() {
    py tests/system/store_cut.py -m before || return 1
    podman network disconnect ${p}_inside ${p}_gateway_1 || return 1
    code=0; py tests/system/store_cut.py -m cut && podman restart -t 5 ${p}_site-store_1 && py tests/system/store_cut.py -m more || code=$?
    podman network connect ${p}_inside ${p}_gateway_1 && [ $code = 0 ] && py tests/system/store_cut.py -m back -rP
}
start store_cut store_cut; finish
# Who holds the CA's key reaches nobody, writes nowhere else, and doesn't have the devices' CA.
closed_off() {
    podman exec ${p}_renewer_1 sh -c '[ "$(ls /sys/class/net)" = lo ] && ! touch /tls/ca/x && ! touch /x && ls /tls/ca' > $out/ca.log 2>/dev/null
    [ "$(tr '\n' ' ' < $out/ca.log)" = "platform.key platform.pem " ] || { cat $out/ca.log; return 1; }
    for part in emqx worker web model devices boards db gateway site-broker site-program site-store site-boards; do
        ! podman inspect ${p}_${part}_1 --format '{{range .Mounts}}{{.Name}} {{end}}' | grep -E "${p}_(platform-|second-|third-)?ca " || return 1
    done
    ! podman inspect ${p}_renewer_1 --format '{{range .Mounts}}{{.Name}} {{end}}' | grep -E "${p}_(second-|third-)?ca " || return 1
    echo "only the renewer has the platform CA's key, and nobody the second one's"
}
start closed_off closed_off
# The site when a part of it is gone. Its broker has only what its program gives it again, from the last list.
site_alone() {
    py tests/system/site_alone.py -m before || return 1
    podman stop -t 5 ${p}_gateway_1 && podman run --rm --network none -v ${p}_gateway:/devices localhost/lean-iot-cloud-demo-device:dev \
        sh -c 'rm -rf /devices/GW-0001/state/*' && podman restart -t 5 ${p}_site-broker_1 || return 1
    py tests/system/site_alone.py -m alone || return 1
    podman start ${p}_gateway_1 && py tests/system/site_alone.py -m back || return 1
    podman stop -t 5 ${p}_site-program_1 && py tests/system/site_alone.py -m no_program || return 1
    podman start ${p}_site-program_1 && py tests/system/site_alone.py -m program || return 1
    # Another gateway in the place of its broker.
    podman stop -t 5 ${p}_site-broker_1 || return 1
    code=0; podman run --rm --network ${p}_site --ip $DEMO_NET.139 --mac-address 02:00:00:00:00:39 -v "$PWD:/work:ro,z" -v ${p}_ca:/run/ca:ro \
        -v ${p}_setup-secrets:/run/setup:ro -w /work -e PYTHONPATH=/work:/work/recon localhost/lean-iot-cloud-demo:dev \
        python -m pytest -q -p no:cacheprovider tests/system/other_gateway.py || code=$?
    podman start ${p}_site-broker_1 && return $code
}
start site_alone site_alone
# Whoever is broken into at the site reaches the cloud by its gateway only: there is no way to any of its addresses, nor out.
no_way_out() {
    cat > $out/reach.py <<'P'
import socket, sys
for to in sys.argv[1:]:
    host, port = to.split(":")
    try:
        socket.create_connection((host, int(port)), 3)
        print(to, "open")
    except OSError as e:
        print(to, e.strerror or e)
P
    podman exec -i ${p}_site-boards_1 python3 - $DEMO_NET.139:8883 $DEMO_NET.10:5432 $DEMO_NET.11:8883 $DEMO_NET.11:8884 $DEMO_NET.12:8080 1.1.1.1:443 \
        < $out/reach.py > $out/reach.log || return 1
    [ "$(grep -c open $out/reach.log)" = 1 ] && grep -q "139:8883 open" $out/reach.log && [ "$(grep -c unreachable $out/reach.log)" = 5 ] || { cat $out/reach.log; return 1; }
    [ "$(podman inspect ${p}_site-broker_1 --format '{{range $n, $x := .NetworkSettings.Networks}}{{$n}} {{end}}')" = "${p}_site " ] || return 1
    [ "$(podman inspect ${p}_gateway_1 --format '{{range $n, $x := .NetworkSettings.Networks}}{{$n}} {{end}}')" = "${p}_inside " ] || return 1
    [ "$(podman exec ${p}_site-program_1 ls /sys/class/net)" = lo ] || return 1
    [ "$(podman exec ${p}_site-store_1 ls /sys/class/net)" = lo ] || return 1
    echo "from the site: its own broker, and nothing else"
}
start no_way_out no_way_out; finish
# The platform CA's key is stolen. First a switch that stops after its first step, and then the whole. Not after the database
# was stopped, as for old_message below: the devices would stay away for up to 10 minutes.
switched() {
    py tests/system/second_ca.py -m before || return 1
    podman run --rm --network none -v ${p}_ca:/out/ca -v ${p}_second-ca:/out/second-ca:ro -v ${p}_platform-ca:/out/tls/ca -v ${p}_broker-tls:/out/tls/broker \
        -v ${p}_worker-tls:/out/tls/worker localhost/lean-iot-cloud-demo-device:dev python3 /usr/local/lib/demo/factory.py switch-ca || return 1
    ./demo.sh switch-ca && py tests/system/second_ca.py -m after
}
start switched switched; finish
# Then a release without the stolen CA, for a board of each kind. And the thief, in the broker's place and at its address.
dropped() {
    py tests/system/drop_ca.py -m before || return 1
    if ./demo.sh release 1.4.0; then echo "it took a release that drops a CA and can be undone"; return 1; fi
    ./demo.sh release 1.4.0 --security-fix && py tests/system/drop_ca.py -m update || return 1
    browser stolen || return 1
    podman stop -t 5 ${p}_emqx_1 || return 1
    code=0; podman run --rm --network ${p}_inside --ip $DEMO_NET.11 --mac-address 02:00:00:00:00:11 -v "$PWD:/work:ro,z" -v ${p}_ca:/run/ca:ro \
        -v ${p}_setup-secrets:/run/setup:ro -w /work -e PYTHONPATH=/work:/work/recon localhost/lean-iot-cloud-demo:dev \
        python -m pytest -q -p no:cacheprovider tests/system/false_cloud.py || code=$?
    podman start ${p}_emqx_1 && [ $code = 0 ] && py tests/system/drop_ca.py -m back
}
start dropped dropped; finish
podman stop -t 1 ${p}_devices_1 >/dev/null
start gone py tests/system/quiet.py -m away; finish
podman start ${p}_devices_1 >/dev/null
start heard_again py tests/system/quiet.py -m back; finish
# A device's last messages, which the broker never acknowledges: it stands
# still while they are sent, and then it is gone. Not after the database was
# stopped: the broker refuses every publish then, and a device that loses its
# connection within a minute of a refusal stays away for up to 10 minutes.
start old_message_before py tests/system/old_message.py -m before; finish
podman pause ${p}_emqx_1 >/dev/null; sleep 5; podman kill ${p}_emqx_1 >/dev/null
start old_message_away py tests/system/old_message.py -m away; finish
podman start ${p}_emqx_1 >/dev/null
start old_message py tests/system/old_message.py -m back; finish
podman stop -t 5 ${p}_db_1 >/dev/null
# The model device comes back while the broker refuses every subscription. It must ask again: database_restarted sends it a command.
model_refused() {
    since=$(date +%s); podman exec ${p}_emqx_1 emqx ctl clients kick d:MODEL-0001 || return 1
    for try in $(seq 40); do
        if podman logs --since $since ${p}_model_1 2>&1 | grep "refuses its subscription"; then return; fi
        sleep 0.5
    done
    echo "its subscription wasn't refused"; return 1
}
start model_refused model_refused; finish
start database_stopped py tests/system/database_stopped.py; finish
podman start ${p}_db_1 >/dev/null
start database_restarted py tests/system/restart.py -m after; finish
start sign_in py tests/system/late_sign_in.py; start healthy py tests/system/healthy.py; finish

podman ps -a > $out/containers.log 2>&1 || true
for part in web db worker emqx boards model devices gateway site-broker site-program site-store site-boards; do podman logs ${p}_${part}_1 > $out/$part-container.log 2>&1 || true; done
podman logs ${p}_worker_1 2>&1 | grep -A30 Traceback > $out/worker-errors.log || true

# An installation from before the renewer: the broker's and the worker's keys, good for a year, among their other secrets.
older() {
    ./demo.sh down || true
    podman volume rm ${p}_platform-ca ${p}_broker-tls ${p}_worker-tls || return 1
    podman run --rm --network none -v ${p}_ca:/out/ca -v ${p}_emqx-secrets:/out/emqx -v ${p}_worker-secrets:/out/worker \
        -v "$PWD/tests/older.py:/older.py:ro,z" -e PYTHONPATH=/usr/local/lib/demo localhost/lean-iot-cloud-demo-device:dev python3 /older.py || return 1
    ./demo.sh up || return 1
    if podman run --rm -v ${p}_emqx-secrets:/a:ro -v ${p}_worker-secrets:/b:ro localhost/lean-iot-cloud-demo-device:dev \
        sh -c 'ls /a /b' | grep -E '^(broker|worker)\.'; then echo "an old key is still there"; return 1; fi
    py tests/system/renewal.py -m older
}
start older older; finish
[ $failed = 0 ] && echo "All passed." || { echo "Logs: $out"; exit 1; }
