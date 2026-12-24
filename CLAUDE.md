# Working in lean-iot-cloud-demo

The rules every project shares are in dev-process's
`docs/agent-rules.md`, imported here from a clone beside this one
(`git clone https://github.com/mmikki/dev-process ../dev-process` if it
is missing):

@../dev-process/docs/agent-rules.md

## This repository

- **It is a demo and must say so.** The warning stays first in the README,
  in `./demo.sh up` and on every page. A change that makes it look ready for
  production is wrong.
- **What it must do** is in `docs/requirements.md`. A change to a duty of
  the cloud updates `docs/duties.md` too, with its test.
- **Its checks:** `scripts/check.sh` runs on the host and starts the
  containers itself; never two at once. CI runs its steps `lint` and `tests`
  as jobs of those names, and `scenarios` nightly: run that one by hand after
  a change to `demo/config_store.py`, `recon/` or the configuration's tables.
- **Never edit `recon/` or `contract/schemas/` by hand:** they are copies from
  the client's release that `device/Containerfile` pins, and a test compares
  them. Move all of them together.
- **Never commit** `build/` or `.tools/`.
