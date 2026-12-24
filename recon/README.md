# The reconciliation, from the client's proof of concept

`cloud.py`, `recon.py`, `dcbor.py` and `device.py` are unchanged copies from
[lean-c-iot-client](https://github.com/mmikki/lean-c-iot-client),
`poc/config-reconciliation/`, Apache 2.0. Don't edit them here: a test
compares them with the pinned release. `demo/config_store.py` keeps their
state in PostgreSQL. `device/model_device.py` runs `device.py`.
