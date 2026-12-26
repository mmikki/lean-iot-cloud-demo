#!/bin/sh
# Measures the demo's limits on this computer (docs/limits.md), in an
# installation of its own. Close other heavy programs first.
set -eu
cd "$(dirname "$0")/.."
export DEMO_PROJECT=lean-iot-cloud-measure DEMO_PORT=18081 DEMO_DEVICES=1 DEMO_BOARDS=0 DEMO_NET=10.213.79
trap './demo.sh reset >/dev/null 2>&1 || true' EXIT; trap 'exit 1' INT TERM
./demo.sh up >/dev/null 2>&1
p=$DEMO_PROJECT
podman run --rm --network ${p}_inside --add-host db:$DEMO_NET.10 --add-host emqx:$DEMO_NET.11 --add-host web:$DEMO_NET.12 \
    -v "$PWD:/work:ro,z" -v ${p}_ca:/run/ca:ro -v ${p}_setup-secrets:/run/setup:ro \
    -e PYTHONPATH=/work:/work/recon localhost/lean-iot-cloud-demo:dev python /work/tools/measure.py &
sleep 25; podman stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' | grep "^$p" >&2 || true
wait
