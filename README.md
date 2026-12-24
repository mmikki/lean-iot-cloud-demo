# lean-iot-cloud-demo

*Working name. Draft for the owner's review: nothing is built yet.*

> **For demonstration only. Don't run this in production.**
>
> This project shows how a cloud can work with devices that use
> [lean-c-iot-client](https://github.com/mmikki/lean-c-iot-client). It runs
> on one computer, for a handful of devices. It is not designed, sized,
> priced or licensed for a real fleet. Before you reuse any part of it, read
> [From demo to production](docs/production.md): licences, scale, cost,
> and what is missing on purpose.

A device proves who it is with its factory certificate, registers, waits to
be released, takes its configuration, sends telemetry and answers commands.
This project is the other end of all that: a broker, a database, a small
back end and a web page to operate it from, with the real client as the
device.

| Document | What it says |
|---|---|
| [docs/requirements.md](docs/requirements.md) | What the demo must do, and in which order |
| [docs/architecture.md](docs/architecture.md) | How it is built, and why |
| [docs/production.md](docs/production.md) | What an integrator must decide before production |
