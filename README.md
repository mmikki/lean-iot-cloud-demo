# lean-iot-cloud-demo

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

## Try it

You need Podman (or Docker, not tested yet) and Python 3 on Linux. The
first start builds five container images, and downloads several more. One of
them holds a compiler and takes 1.7 GB.

```sh
./demo.sh up
```

It prints the page's address, on this computer only, and three operators'
passwords. Every key and password is made new for your installation.

1. Sign in as **releaser** and open `DEMO-0001`. It is connected but held:
   it may register, and nothing else. **Release** it, with a reason.
2. Its configuration arrives, its telemetry starts, and the chart grows.
3. Sign in as **operator**, for example in a private window. Send a **ping**.
   Change the `telemetry` domain's `interval_s`.
4. Release `MODEL-0001` too, then run `./demo.sh local-edit 30`: a technician
   changes its interval on site. The page shows the drift, and you decide.
5. Run `./demo.sh release 1.1.0`: new firmware is signed, checked and listed under
   **Firmware**. Sign in as **maintainer**, open `FW-0001`, held or not, and **Update** it: it
   reads the firmware, restarts on trial and confirms itself, in less than half a minute.
6. Run `./demo.sh release 1.2.0 --broken`. Under **Firmware**, start a rollout of it to `FW-0001` and `FW-0002`,
   one of them first. That one goes back to 1.1.0, the rollout stops, and the other one never gets the bad version.
   A version that installs and then raises an alarm stops it too: after the first ones it waits 10 minutes, or as long as you say.
   **End** it, make 1.3.0 without `--broken`, and roll that out to all three. A fourth rollout within the hour is refused, and is an alarm:
   [how much may be sent down](docs/data-model.md#how-much-may-be-sent-down).
7. See a device that is **connected and does nothing**. Release `DEMO-0002`, and as the operator set
   its `health` domain to `{"interval_s": 300}`: a report every 5 minutes instead of every hour. Then
   run `./demo.sh break DEMO-0002 sensor`. Within about a minute there are alarms, though it is still
   connected. `./demo.sh repair DEMO-0002` makes it well, and
   `./demo.sh break DEMO-0002 modem` gives it a simulated modem with a strong signal and a bad connection.
   With `flood` it publishes more than its own limit allows, and says so.
   If the first report came too soon to show it all, the next one does, or run the command again.
8. See a **site behind one gateway**. Under **Sites**, `FW-0101` to `FW-0103` are plugged in at `site-1`, and reach the cloud
   only through `GW-0001`. As the releaser, release the gateway, then `FW-0101`: it does all that the others do. `FW-0103` is
   genuine, but nobody said that it belongs there. **Add** it, and it registers within five minutes.
   Cut its link for a minute, with `podman stop lean-iot-cloud-demo_gateway_1` and then `start`: its chart has no hole afterwards.
9. **Hold** a device, or as the releaser **shut it out**. Under **Batches**, do the same to many
   at once. Then look at the audit. The cloud does it without you to a device that tries to publish or
   to listen as another one. `./demo.sh down` and `ACT_BY_ITSELF=no ./demo.sh up` turn that off.
10. **Hold the whole fleet** with one button, on the page **Devices** as the operator. Every device stops sending within seconds,
   and stays connected. As the releaser, **lift** it: each has again what it had before. It is no emergency stop: what a
   device's machine does without the cloud is up to its application.

`DEMO-…` devices and the gateway run the real client on Linux. `FW-…` devices run it as firmware, on
emulated boards in QEMU. QEMU's board has no source of random numbers, so theirs come from a
seed: a real device needs a real source. `MODEL-0001` is a small Python model of
a device, because the client's reference application takes no local edits.

The broker's certificate lives for 30 days, and is renewed by itself after 20. `./demo.sh renew`
does it now, as after a theft: the devices stay connected. If the key of the CA behind it is stolen, `./demo.sh switch-ca`
moves the cloud to a second CA, which the devices trust already. Then a signed release takes the stolen one out of the
boards, and the page **Firmware** says who still trusts it:
[docs/production.md](docs/production.md#when-the-platform-cas-key-is-stolen).

`./demo.sh down` stops everything. `./demo.sh reset` also deletes the demo's
keys and data. `scripts/check.sh` runs the checks that CI runs, in an
installation of their own.

## Read more

| Document | What it says |
|---|---|
| [docs/requirements.md](docs/requirements.md) | What the demo must do, and in which order |
| [docs/architecture.md](docs/architecture.md) | How it is built, and why |
| [docs/data-model.md](docs/data-model.md) | The tables, what they mean, and the rules the database keeps |
| [api/openapi.yaml](api/openapi.yaml) | The web API |
| [docs/site.md](docs/site.md) | A site whose devices reach the cloud through one gateway: its own broker, and who is let in there |
| [docs/software-updates.md](docs/software-updates.md) | How devices get new software, and what stops a bad version |
| [docs/health.md](docs/health.md) | How a device tells how it is, and what raises an alarm |
| [docs/duties.md](docs/duties.md) | Each duty of the cloud, where the demo does it, and the test that shows it |
| [docs/limits.md](docs/limits.md) | What the demo takes, measured |
| [docs/licences.md](docs/licences.md) | Every component and its licence |
| [docs/production.md](docs/production.md) | What an integrator must decide before production |

## Related projects

| Project | What it is |
|---|---|
| [lean-c-iot-client](https://github.com/mmikki/lean-c-iot-client) | The client in the device. The `DEMO-…` and `FW-…` devices run it |
| [lean-iot-gateway](https://github.com/mmikki/lean-iot-gateway) | A reference MQTT server for the client, in Rust with PostgreSQL: an alternative to a broker such as EMQX. Early, and not for production |
| [tiny-test-harness](https://github.com/mmikki/tiny-test-harness) | Tests embedded applications from the outside. The client's system tests run on it |
| [tls-handshake-lab](https://github.com/mmikki/tls-handshake-lab) | Learn TLS by running real handshakes and seeing inside them |
