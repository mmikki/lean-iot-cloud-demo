#!/bin/sh
# The experiments of docs/architecture.md, section 7. Leaves nothing behind.
#   experiments/run.sh [pytest's options]
set -eu
cd "$(dirname "$0")/.."
n=demo-exp img=localhost/lean-iot-cloud-demo:dev run=build/experiments
# With -v: their images make volumes without a name.
clean() { podman rm -f -v -t 1 $n-db $n-emqx >/dev/null 2>&1 || true; podman network rm -f $n >/dev/null 2>&1 || true; }
trap clean EXIT; clean
rm -rf $run; mkdir -p $run/pki $run/secrets $run/tls
podman build -q -t $img . >/dev/null
podman run --rm -v "$PWD:/work:z" -w /work $img python experiments/pki.py $run/pki
secret() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; }
api=$(secret) dbpw=$(secret) admin=$(secret)
printf %s "$dbpw" > $run/secrets/db-password
printf 'worker:%s:administrator:connections,access_control\n' "$api" > $run/secrets/api-key
cp $run/pki/*-ca.pem $run/secrets/; cp $run/pki/manufacturer-ca.pem $run/secrets/device-cas.pem; cat $run/pki/broker.pem $run/pki/broker.key > $run/tls/broker.pem; cp $run/pki/platform-ca.pem $run/tls/ca.pem; chmod 644 $run/secrets/* $run/tls/*
podman network create $n >/dev/null
podman run -d --name $n-db --network $n --network-alias db -e POSTGRES_DB=demo -e POSTGRES_PASSWORD="$admin" \
    -v "$PWD/db/schema.sql:/docker-entrypoint-initdb.d/1.sql:ro,z" docker.io/library/postgres:18 >/dev/null
until podman exec $n-db pg_isready -q -h 127.0.0.1 -U postgres -d demo; do sleep 0.3; done
podman exec $n-db psql -q -U postgres -d demo -c "ALTER ROLE demo_emqx PASSWORD '$dbpw'"
podman run -d --name $n-emqx --network $n --network-alias emqx -e EMQX_SECURITY_PROFILE=hardened \
    -e EMQX_NODE__COOKIE="$(secret)" -e EMQX_DASHBOARD__DEFAULT_PASSWORD="$(secret)" \
    -v "$PWD/broker/emqx.conf:/opt/emqx/etc/emqx.conf:ro,z" \
    -v "$PWD/$run/secrets:/run/secrets:ro,z" -v "$PWD/$run/tls:/run/tls:ro,z" docker.io/emqx/emqx:6.3.3 >/dev/null
i=0; until podman logs $n-emqx 2>&1 | grep 'is running now' >/dev/null; do
    i=$((i + 1)); [ $i -lt 60 ] && podman container inspect -f '{{.State.Running}}' $n-emqx | grep -q true || { podman logs $n-emqx 2>&1 | tail -20 >&2; exit 1; }
    sleep 0.5; done
py() { podman run --rm --network $n -v "$PWD:/work:z" -v "$PWD/$run/pki:/run/pki:ro,z" -e PYTHONDONTWRITEBYTECODE=1 \
    -e ADMIN_DSN="host=db dbname=demo user=postgres password=$admin" -e EMQX_API_SECRET="$api" \
    -w /work $img python -m pytest -q -p no:cacheprovider "$@"; }
s=0
py experiments/test_schema.py experiments/test_broker.py "$@" || s=1
podman stop -t 2 $n-db >/dev/null
py experiments/test_db_down.py || s=1
[ $s = 0 ] || podman logs $n-emqx 2>&1 | grep -iE 'error|warn' | cut -c1-400 | tail -12
exit $s
