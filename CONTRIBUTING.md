# Contributing

Thank you for your interest. This is a hobby project, maintained on a best-effort basis: there is no release schedule, and replies to
issues and pull requests may take a while.

**It is a demo, and must stay one.** A change that makes it look ready for production is wrong. Before you reuse any part of it, read
[From demo to production](docs/production.md).

New to the code? The [README](README.md) says how to try it, [docs/requirements.md](docs/requirements.md) what it must do, and
[docs/architecture.md](docs/architecture.md) how it is built.

## Running the checks

They run on Linux, with [Podman](https://podman.io/docs/installation) and Python 3. `scripts/check.sh` runs what each pull request
gets, `lint` and `tests`, in an installation of its own. Never run two at once. `scripts/check.sh scenarios` runs the client's own
configuration scenarios; it is slow and runs nightly on GitHub. Run it by hand after a change to `demo/config_store.py`, `recon/` or
the configuration's tables.

## Pull requests

- **Keep each pull request to one change,** with its tests, and update the documents that it affects. A change to a duty of the cloud
  updates [docs/duties.md](docs/duties.md) too, with its test.
- **Don't edit `recon/` or `contract/schemas/` by hand.** They are copies from the client's release that `device/Containerfile` pins,
  and a test compares them. They move together, with the client's version.
- **Begin the description with `Intent:`**, one line on what the change is for, and `Areas:`, the areas of
  [.github/evidence.toml](.github/evidence.toml) that it touches. Then what changed, how you checked it, and any judgement call that you
  made without asking.
- **Read the evidence pack,** a comment that a script writes on each pull request: what the change touches, and what it weakens. Explain
  each of its flags by its ID under `## Explanation` ([how](https://github.com/mmikki/dev-process/blob/main/evidence/README.md)).
- **The checks must pass,** and the owner approves it.

The way of working is described in [dev-process](https://github.com/mmikki/dev-process/blob/main/docs/release-process.md), shared with
lean-c-iot-client and lean-iot-gateway.

## AI-assisted contributions

Most changes here are made by the owner's AI agent, under its own account, `mmikki-agent`, and approved by the owner. Other
AI-assisted contributions are welcome on the same terms as any other:

- **You are responsible for every line.** Review and understand it, run the checks, and be ready to explain it.
- **Say so in the pull request,** and keep any co-author lines in the commits.

## Reporting problems

Report bugs and ideas as GitHub issues. Report security problems privately, as [SECURITY.md](SECURITY.md) describes, not in public
issues.

By contributing, you agree that your contribution is licensed under the project's licence, Apache-2.0 ([LICENSE](LICENSE)). The
components it runs keep their own licences ([docs/licences.md](docs/licences.md)).
