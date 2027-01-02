# Architecture

Status: built as designed, on 2026-12-24. What the tests changed is marked in
sections 5 and 7.

Its two contracts are [api/openapi.yaml](../api/openapi.yaml), for operators and
programs, and the client's own `api/` directory, for devices. The data is in
[data-model.md](data-model.md).

## 1. The parts

```mermaid
flowchart LR
    F["Demo factory<br/>CAs, certificates"]
    D["Devices<br/>iotc-ref, the real client"]
    B["EMQX<br/>one node"]
    W["Worker<br/>registration, configuration,<br/>commands, access"]
    DB[("PostgreSQL<br/>platform")]
    T[("PostgreSQL<br/>telemetry")]
    U["Web<br/>API and pages"]
    O["Operator, releaser"]

    F -. "identity" .-> D
    M["Maker<br/>signing keys, firmware"]
    E["Emulated boards<br/>the client's firmware"]
    F -. "identity" .-> E
    M -. "boot loader,<br/>first version" .-> E
    D <-- "mutual TLS" --> B
    E <-- "mutual TLS" --> B
    B <-- "own listener, own CA" --> W
    B -- "reads access rules" --> DB
    W <--> DB
    W -- "telemetry interface" --> T
    U <--> DB
    U -- "reads" --> T
    O --> U
    R["Renewer<br/>the key of the platform's CA in use"]
    R -. "new certificate" .-> B
    R -. "new certificate" .-> W
    W -- "end session, shut out" --> B
    S["The site's boards"] <-- "mutual TLS" --> L["The site's broker<br/>Mosquitto"]
    L <-- "a socket" --> G["Gateway<br/>iotc-ref, forwarder"]
    L <-- "a socket" --> K[("Store<br/>the site's readings")]
    G <-- "mutual TLS" --> B
    F -. "identity" .-> S
    F -. "identity" .-> G
```

| Part | Does | Never |
|---|---|---|
| **EMQX** | Checks certificates, and each publish and subscription against the rules | Decides who is released |
| **Worker** | Everything that talks to devices: stores what they send, then answers. Orders updates, a few devices first, and gives out the firmware by the piece | Serves web pages |
| **Web** | The API and the pages. Writes requests to the database | Talks to the broker, or holds its credentials |
| **PostgreSQL** | The one place where the state is kept | |
| **Demo factory** | Runs once, makes the CAs and certificates. After a theft, `./demo.sh switch-ca` has it give the renewer the platform's second CA in place of the first, and makes the next spare. Tells the maker and the cloud whom a release shall trust | Goes back to the first CA |
| **Renewer** | Gives the broker and the worker new certificates with new keys, every 20 days | Has a network, or the manufacturer's CA. It holds the key of the platform's CA that is in use: whoever has that can be the broker or the worker. It never sees the second one's before the switch |
| **Maker** | Runs once, and for each release, without a network: makes the signing keys, and builds and signs the firmware | Gives a signing key to any other part |
| **Publish** | Runs once for each release: checks the maker's signature with the public keys, and whom the firmware trusts, and stores it | Changes a release, or anything else |
| **Emulated boards** | The client's firmware on FreeRTOS, in QEMU, started by its boot loader | Has a real source of random numbers: QEMU's board has none, so it gets a seed at each start |
| **The site:** a gateway, a broker, a program, a store and boards | Devices that reach the cloud only through one other: [site.md](site.md), section 2 | Has a way to the cloud but the gateway's own connection |

Web and worker are the same Python project, but separate processes with
separate database users. Somebody who breaks into the web part, which is
the most exposed, gets no connection to the devices. They could still write
requests in an operator's name: [data-model.md](data-model.md), section 5, says
what that means for production.

## 2. Main decisions

| # | Decision | Why | Instead of |
|---|---|---|---|
| A-1 | Our own worker takes messages from the broker | "Store, then answer" is the heart of the design. In our code it can be read and tested, and moved to another broker | EMQX's rule engine writing to the database |
| A-2 | EMQX reads its access rules from a PostgreSQL function | Released or not is one row, so the rule and what the operator sees can't differ | Rule files, or a copy of the rules in EMQX |
| A-3 | EMQX, not Mosquitto | It can shut out one device by itself. Mosquitto needs something in front of it for that | Mosquitto, which is open source |
| A-4 | Telemetry goes through one small interface to tables of its own | It is the part most integrators will replace | Telemetry joined with the platform's tables |
| A-5 | Plain PostgreSQL for the demo's telemetry | One database to run, and enough for a demo | A time-series database |
| A-6 | The broker's commands (end a session, shut out) are behind one small adapter | EMQX's API is then in one file, and AWS IoT Core could be another | Calls to EMQX spread through the code |
| A-7 | The reconciliation is the client's proof of concept, copied unchanged | It is proven by its own tests, and a test compares the copy with the client's release | Writing it again |
| A-8 | No table of outgoing messages | Every answer to a device is one that it asks for again | An outbox |
| A-9 | The worker checks each request a second time | A request can wait while the device or the operator's rights change | Trusting the web part |
| A-10 | One page and one plain JavaScript file, using the same API as any program | Nothing to build, and the API is proven by being used | A separate front-end application |
| A-11 | One device is a Python model, `MODEL-0001` | It takes local edits, so drift and conflicts can be seen. It is the client's proof of concept's device, and says that it is a model | Showing only what the reference application does |
| A-12 | The worker waits for the database and connects again by itself. The broker keeps what it hasn't acknowledged | Podman starts no container while one it depends on is stopped, so the worker stayed dead after the database came back | Ending, and leaving the restart to the container engine |
| A-13 | The database, the broker and the web part have fixed addresses, listed in every part's hosts file, and fixed hardware addresses. With Podman, the parts' network has no name server | A name lookup nobody answers takes 20 seconds, which no other timeout covers. Podman 4.9, as in Ubuntu 24.04, leaves lookups unanswered after a part starts or stops, and one part after another stood still. With a new hardware address at each start, the others went on sending to the old one for up to 45 seconds | Shorter lookups in our own code, which leaves out EMQX, and doesn't help when no answer comes for longer |
| A-14 | The emulated boards have a name server of their own, which knows the same list | The firmware has no hosts file. It also looks up no name without a dot, so the broker is `emqx.internal` too | An address in place of the name, which the certificate would have to hold |
| A-15 | A health report is checked by the client's schema, except that new names are taken | Devices are updated at different times than the cloud. A strict check would lose the report of just the newest ones | Refusing what the schema doesn't have, as for the other messages |
| A-16 | A certificate and its key are one file, replaced in one step. The broker reads it again by itself, at most two minutes later | Two files can be read when only one of them is new. Seen with EMQX 6.3.3: 119 new connections during a renewal, and none failed | Two files, or a restart of the broker, which ends every connection |
| A-17 | The worker looks at the certificate that the broker serves, not the renewer at the one that it made | The renewer has no network to tell anybody. And a new certificate that the broker didn't take is noticed too | An alarm from the renewer |
| A-18 | Without a person, the cloud acts only on what a device tries under another's name | The broker takes the name from the certificate, so nobody else can be the cause, and no healthy device does it. When the database is away, the broker refuses each device its own topics too: acting on that would hold every healthy device at once | Acting on every alarm, or on none |
| A-19 | A site's devices are known to one file, which takes the gateway's name off a topic and puts it on again ([site.md](site.md)) | The rest of the worker handles a device in the same way, whichever way it came | A second handler for sites, or a copy of the devices' code in the gateway |
| A-20 | A gateway's word counts for the devices of its own site only, by our database, and gives nobody a right | A gateway that is broken into can then lie about its own site, and nothing else | Trusting the topic, as the broker lets a gateway publish anything below its name |
| A-21 | The site's broker is Mosquitto, with its dynamic security plugin and no memory of its own. The site program gives it the rules after each start | It is small enough for a gateway, and the list stays the only word on who is let in | Rules that the broker keeps, which could differ from the list after a restart |
| A-22 | The site has a network of its own, and its broker shares only a socket in a volume with the gateway | Nothing can be routed from the site to the cloud, whatever a program there does | One network, and rules in a firewall |
| A-23 | A switch to the second CA is one file, written first, and all else follows from it. It restarts the broker and the worker | Whatever stops it, the next start goes on, and none goes back to the stolen CA. A renewal ends no connection, but here the thief's must end | Copying the second CA over the first, which `./demo.sh up` would undo |
| A-24 | Whom a board trusts is in its signed firmware, so a site's boards have their own, as another model. The cloud reads the CAs out of each signed file | The version then tells who trusts a stolen CA, and only an update that the maker signed changes it. Neither kind takes the other's file | One firmware with the gateways' CA in it too: whoever stole that CA's key could then pose as the cloud to every board |
| A-25 | The fleet's hold is one row that the broker's rules read, and no device's access changes | It counts at once for any number of devices and without the worker, and lifting it can't release one that was held for another reason | A hold on each device: slow for a large fleet, and nobody would know afterwards which to release. Or a rule in EMQX, which the database wouldn't know of |
| A-26 | Any new alarm on an updated device stops its rollout, whatever its kind | Nobody can say beforehand how a version will fail. Stopping wrongly costs a person's look, and each device can cause it once | A list of kinds, or a share of the devices: it would miss the fault nobody thought of, and a few first devices are too few for a share |
| A-27 | Unusual traffic is an alarm only, and the broker refuses what is far above it | The broker's limit protects the others meanwhile, and one button holds the device. EMQX can't slow a connection down, so its limit must be above all that a healthy device sends: whatever it refuses is lost | A hold without a person, as lean-iot-gateway does: an attack or a fault of ours could then stop healthy devices. Or the limit alone, of which nobody would be told |

## 3. A device's first connection

```mermaid
sequenceDiagram
    participant D as Device
    participant B as EMQX
    participant W as Worker
    participant P as PostgreSQL
    participant R as Releaser
    D->>B: connect with its certificate
    B->>P: what may this device do?
    P-->>B: limited
    D->>W: registration
    W->>P: store it
    W->>D: hold
    Note over D: connected, its gate shut
    R->>P: release (through the web part)
    P-->>W: a request is waiting
    W->>P: widen the access rules
    W->>D: configuration: telemetry on
    D->>W: report: I have it
    W->>D: stored
    Note over D: its gate opens
    D->>W: telemetry
```

**The order matters.** The broker's rules are widened before the device
is told `stored`; otherwise its first telemetry would be refused. And
`stored` waits until the device reports the configuration we want, so a
device that was away through a change doesn't work with the old one. A
device asks again on its own schedule, up to 5 minutes apart, so the worker
also sends the new word at once.

**To hold a device, the order is the reverse:** narrow the rules, end its
session, and answer its next registration `hold`. EMQX's documentation
says that a changed rule doesn't stop a subscription already made, and that
a kept session brings its subscriptions back, so the session must be
deleted, not only disconnected.

## 4. The database

[data-model.md](data-model.md) describes it.

## 5. What must be set in EMQX

Its defaults aren't safe for this. [broker/emqx.conf](../broker/emqx.conf) has
the settings, and the experiments test each:

| Setting | Why |
|---|---|
| `EMQX_SECURITY_PROFILE=hardened` | Failures deny, and default passwords are refused. The default profile is the older, looser one |
| `authorization.no_match = deny` | The default is allow |
| `authorization.sources`: only PostgreSQL | The built-in rules file allows everything at its end, in the looser profile |
| `authorization.cache` and `node_cache`: off | **Two caches, both on by default.** With the second still on, a device kept its old rights after a hold, and kept them even with the database stopped. The entries live a minute |
| Two listeners, each with its own CA and zone | The rules function gets the zone, which a client can't choose. A device whose certificate says `worker` is still a device |
| User name and client ID from the certificate | A client can't name itself |
| `clientid_override`, with `d:` before a device's ID and `b:` before the back end's | **Found by a test.** A client ID is one session in the whole broker, whichever the listener. A device whose certificate said `worker` got none of the worker's rights, but pushed it off the broker |
| A rule that republishes refused publishes to `demo/refused` | The worker makes an alarm of them |
| `max_packet_size`, `max_session_expiry_interval` | The defaults are 1 MB and forever |
| `sys_event_messages` for clients | The worker sees who comes and goes. A clone shows as a session `discarded` |
| REST API with a key made at the first start | Not published to the host |

EMQX reads the certificate's common name, not its serialNumber, so the
demo factory puts the serial number in both.

**With caches off, every message costs a database query.** That suits a
demo. Production needs the caches, and then a hold must also clear them:
[production.md](production.md), section 3.

## 6. The telemetry interface

```python
class TelemetrySink(Protocol):
    def store(self, readings: list[Reading]) -> None: ...
```

The demo has one implementation, for PostgreSQL. In production the data
would more likely not pass through this worker at all, but go from the
broker to a stream or to object storage: production.md, section 4.

## 7. Proven by experiment

Run on 2026-12-24 with EMQX 6.3.3 and PostgreSQL 18, by `experiments/run.sh`
and `experiments/poc.sh`:

| # | Question | Answer |
|---|---|---|
| 1 | Does EMQX take its rules from the function, at once, and deny when PostgreSQL is stopped? | Yes, once both caches are off |
| 2 | Can a device named like the back end, or `#`, get more than its own rights? | No |
| 3 | Do release, hold and block act on a connected device? | Yes. Ending the session also ends its subscriptions. A blocked device is refused with a reason code (0x8A), so it backs off |
| 4 | Can the reconciliation keep its state in PostgreSQL, unchanged? | Yes. All 368 of its own scenarios pass, with 63,633 operations each saved to PostgreSQL and loaded back, 300 random runs with lost messages among them |
| 5 | Does the worker see connections, and a clone? | Yes |
| 6 | Can a device disturb the back end by its name alone? | **It could,** until each listener had its own prefix for client IDs (section 5) |
