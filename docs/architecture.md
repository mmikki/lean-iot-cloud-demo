# Architecture

Status: draft of 2026-12-24, for the owner's review.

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
    D <-- "mutual TLS" --> B
    B <-- "own listener, own CA" --> W
    B -- "reads access rules" --> DB
    W <--> DB
    W -- "telemetry interface" --> T
    U <--> DB
    U -- "reads" --> T
    O --> U
    W -- "end session, shut out" --> B
```

| Part | Does | Never |
|---|---|---|
| **EMQX** | Checks certificates, and each publish and subscription against the rules | Decides who is released |
| **Worker** | Everything that talks to devices: stores what they send, then answers | Serves web pages |
| **Web** | The API and the pages. Writes requests to the database | Talks to the broker, or holds its credentials |
| **PostgreSQL** | The one place where the state is kept | |
| **Demo factory** | Runs once, makes the CAs and certificates | Runs again by itself |

Web and worker are the same Python project, but separate processes with
separate database users. Somebody who breaks into the web part, which is
the most exposed, gets no connection to the devices. They could still write
requests, so the release request is a database permission of its own.

## 2. Main decisions

| # | Decision | Why | Instead of |
|---|---|---|---|
| A-1 | Our own worker takes messages from the broker | "Store, then answer" is the heart of the design. In our code it can be read and tested, and moved to another broker | EMQX's rule engine writing to the database |
| A-2 | EMQX reads its access rules from a PostgreSQL view | Released or not is one row, so the rule and what the operator sees can't differ | Rule files, or a copy of the rules in EMQX |
| A-3 | EMQX, not Mosquitto | It can shut out one device by itself. Mosquitto needs something in front of it for that | Mosquitto, which is open source |
| A-4 | Telemetry goes through one small interface to tables of its own | It is the part most integrators will replace | Telemetry joined with the platform's tables |
| A-5 | Plain PostgreSQL for the demo's telemetry | One database to run, and enough for a demo | A time-series database |
| A-6 | The broker's commands (end a session, shut out) are behind one small adapter | EMQX's API is then in one file, and AWS IoT Core could be another | Calls to EMQX spread through the code |
| A-7 | Web pages made on the server, with little JavaScript | Nothing to build, and easy to read | A separate front-end application |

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
    W->>B: clear the device's cached rules
    D->>W: the same registration, asked again
    W->>D: stored
    Note over D: its gate opens
    W->>D: configuration: telemetry on
    D->>W: telemetry
```

**The order matters.** The broker's rules are widened before the device
is told `stored`; otherwise its first telemetry would be refused. A device
asks again on its own schedule, up to 5 minutes apart, so the worker also
sends the new word at once.

**To hold a device, the order is the reverse:** narrow the rules, end its
session, and answer its next registration `hold`. EMQX's documentation
says that a changed rule doesn't stop a subscription already made, and that
a kept session brings its subscriptions back, so the session must be
deleted, not only disconnected.

## 4. The database

| Schema | Tables |
|---|---|
| `platform` | `device`, `registration`, `access` (limited or released), `command`, `config_desired`, `config_reported`, `content`, `alarm`, `operator`, `audit` |
| `telemetry` | `reading`: device, time, name, value |

- **No foreign key crosses the two schemas.** The serial number is the only
  link, so telemetry can move out.
- **EMQX's own database user** may read one view, `device_rules`, and
  nothing else.
- **The audit table can only be added to,** by either process.
- **Requests from the web part are rows,** which the worker takes in order.
  A restart loses none.

## 5. What must be set in EMQX

Its defaults aren't safe for this, and each line gets a test:

| Setting | Why |
|---|---|
| Client certificate required, from the manufacturer's CA only | ACC-2 |
| User name and client ID taken from the certificate | ACC-2 |
| No matching rule: deny. The default is allow | ACC-4 |
| A failing rules database: deny | ACC-4 |
| The built-in rules file removed: it ends by allowing everything | ACC-4 |
| The back end's listener on the internal network, with its own CA, and its rights tied to that listener | ACC-5 |
| The dashboard not published, its first password made at the first start | DEMO-5 |

EMQX reads the certificate's common name, not its serialNumber, so the
demo factory puts the serial number in both.

## 6. The telemetry interface

```python
class TelemetrySink(Protocol):
    def store(self, readings: list[Reading]) -> None: ...
```

The demo has one implementation, for PostgreSQL. In production the data
would more likely not pass through this worker at all, but go from the
broker to a stream or to object storage: production.md, section 4.

## 7. To prove first

Before building on them, each with a small experiment:

1. EMQX takes its rules from the view, and denies when PostgreSQL is stopped.
2. A device certificate named like the back end gets none of its rights.
3. Release, hold and shut out act on a connected device as section 3 says.
4. The proof of concept's reconciliation code can keep its state in
   PostgreSQL without being rewritten.
