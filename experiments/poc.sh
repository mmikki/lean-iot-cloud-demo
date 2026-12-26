#!/bin/sh
# Experiment 4 (docs/architecture.md, section 7): the client's own scenarios,
# from the release the devices' image is built from. Each part has its own
# database. POC=<directory> takes them from elsewhere.
set -eu
cd "$(dirname "$0")/.."
img=localhost/lean-iot-cloud-demo:dev n=demo-poc
clean() { podman rm -f -t 0 $(podman ps -aq --filter name=^$n-) >/dev/null 2>&1 || true; podman network rm -f $n >/dev/null 2>&1 || true; }
trap clean EXIT; trap 'exit 1' INT TERM; clean
rm -rf build/poc; mkdir -p build/poc
podman build -q -t $img . >/dev/null
if [ -z "${POC:-}" ]; then
    podman build -q -t localhost/lean-iot-cloud-demo-device:dev device >/dev/null
    mkdir build/poc/pinned; POC=build/poc/pinned
    podman run --rm localhost/lean-iot-cloud-demo-device:dev tar -C /usr/local/share/lean-c-iot-client/poc -c . | tar -x -C $POC
fi
cp "$POC"/*.py build/poc/; cp experiments/poc_conftest.py build/poc/conftest.py
podman network create $n >/dev/null
# fsync off: throwaway data. Trust: nobody else is on this network.
podman run -d --name $n-db --network $n -e POSTGRES_HOST_AUTH_METHOD=trust --tmpfs /var/lib/postgresql \
    -v "$PWD/db/schema.sql:/schema.sql:ro,z" docker.io/library/postgres:18 -c fsync=off -c synchronous_commit=off >/dev/null
until podman exec $n-db pg_isready -q -h 127.0.0.1 -U postgres; do sleep 0.3; done
# Its address, so that the parts don't ask Podman's name server, which fails now and then under their load.
ip=$(podman inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' $n-db); [ -n "$ip" ]
s=0 pids=
for part in ${PARTS:-"test_acks.py,test_fallback.py,test_limits.py,test_rebase.py,test_phase3.py" test_windfarm.py shard0 shard1 shard2}; do
    case $part in shard*) export_shard=${part#shard} files="test_phase1.py test_phase2.py" ;;
    *) export_shard= files=$(echo "$part" | tr , " ") ;; esac
    db=p$(echo "$part" | cksum | cut -d' ' -f1)
    podman exec $n-db createdb -U postgres "$db"
    # The roles belong to the whole server: the second time they exist already.
    podman exec $n-db sh -c "sed 's/^CREATE ROLE \\(.*\\) LOGIN;/DO \$\$ BEGIN CREATE ROLE \\1 LOGIN; EXCEPTION WHEN duplicate_object THEN END \$\$;/' /schema.sql | psql -q -v ON_ERROR_STOP=1 -U postgres -d $db" >/dev/null
    podman run --rm --init --name $n-$db --network $n --add-host "db:$ip" -v "$PWD:/work:ro,z" -w /work/build/poc -e PYTHONDONTWRITEBYTECODE=1 -e RECON_DEVICE=py -e SHARD="$export_shard" \
        -e ADMIN_DSN="host=db dbname=$db user=postgres" $img \
        python -m pytest -q -p no:cacheprovider --durations=2 $files ${K:+-k "$K"} > "build/poc/$db.log" 2>&1 &
    pids="$pids $!"
done
for p in $pids; do wait "$p" || s=1; done
tail -n "${LINES_EACH:-12}" build/poc/p*.log
exit $s
