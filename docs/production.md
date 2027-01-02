# From demo to production

The licence notes are a
starting point, not legal advice. Check the terms of the exact versions you
use.

**The demo answers one question: how do the cloud and the client work
together?** It doesn't answer what your platform should be built from, how
large it must be, or what it will cost. Those answers are different for
each product, and this page lists the questions.

## 1. What to keep, and what to replace

| Part of the demo | For production |
|---|---|
| The rules: store then answer, limited until released, nothing irreversible | **Keep.** They are what makes the system safe |
| Limits on what is sent down, in the database | **Keep,** with your own numbers: [data-model.md](data-model.md#how-much-may-be-sent-down). Say which of your commands make a device safe, and count them apart |
| The messages and their schemas | **Keep.** They are the client's contract |
| PostgreSQL for devices, registrations, configuration and audit | **Often kept,** with backups, a standby and a maintenance plan |
| PostgreSQL for telemetry | **Usually replaced,** by an analytics platform (section 4) |
| EMQX, one node | **Decide:** licence, cluster or managed service (section 2) |
| The worker, one process | **Rework** for several at once (section 3) |
| The web pages and roles | **Replace** with your own operations tools and sign-on |
| The demo factory | **Never use.** Real device keys are made in the device or its secure element, and the CA's key is kept offline or in an HSM |
| The renewer | **Replace** with your CA's own means, such as ACME, with the CA's key in an HSM. **Keep** the short life, the new key each time and the alarm |
| The platform's spare CA | **Keep** the two in every device from the start. The second one's key belongs in another HSM, or offline, at another place than the first and with other people |

### When the platform CA's key is stolen

Whoever has it can pose as the cloud to every device, and as the worker to the broker. New certificates don't help,
as the devices take whatever that CA signs. Two steps do:

1. **The cloud moves to the second CA,** which the devices trust already: `./demo.sh switch-ca`. The broker and the worker
   start again with new certificates, and every connection ends, also the thief's. From then on neither accepts anything from the first CA.
   There is no way back to it.
2. **An update takes the first CA out of the devices,** and gives them a new spare. **Only this ends the danger for the devices.**
   `./demo.sh release 2.0.0 --security-fix` makes it, and a rollout on the page Firmware brings it to the boards. The maker takes
   the CAs from the factory: the one in use and the spare. Nobody types them, and it refuses such a release without
   `--security-fix`, as an older version would bring the stolen CA back.

**The page Firmware says who still trusts the stolen CA,** who doesn't, and for whom it can't tell. Look at the last ones too:

- **A device that stays away** may be held by a false cloud. It can delay the update, but can't install one of its own, as the device
  checks the maker's signature.
- **The demo's Linux devices, its gateway and `MODEL-0001` have their CAs in files.** No version tells of them and no update reaches
  them, so they go on trusting the stolen CA. In a product those files belong in the read-only, signed part of the system.
- **It is the device's own word.** One that has been taken over can say any version.

What a product needs for this, from its first version on:

- **The CAs are part of the signed image,** and nothing outside it can add another. Then the version in a device's
  registration tells which CAs it trusts. The demo reads them out of each signed file before it takes it, and refuses one that
  doesn't trust the cloud's present CA, still trusts a stolen one, or trusts one that nobody knows.
- **The first step comes first,** on every node. A device without the first CA refuses a cloud that still uses it. With this firmware
  it goes back by itself, as it can't confirm an update without its cloud.
- **Devices that trust others need their own firmware.** A site's boards know their gateway's CA only. So each release has files for
  them too, and a board refuses the other kind's.

**The demo shows one theft.** The switch makes a third CA, the new spare, but nothing goes over to that one.

**The gateways' CA has no second one in the demo.** The boards at a site trust it alone. Whoever has its key can pose as the gateway to
them, and as a gateway to the cloud.

## 2. Licences

| Part | Licence | Watch for |
|---|---|---|
| lean-c-iot-client | Apache 2.0 | |
| This demo's code | Apache 2.0 | It doesn't change the licences of what it runs |
| **EMQX, 5.9 and later** | **Business Source License 1.1. Not open source** | One node is free to run. A cluster needs a commercial licence. So does offering EMQX as a service, or embedding it in a product you sell |
| PostgreSQL | PostgreSQL License, permissive | |
| TimescaleDB, if you add it | Two editions: Apache 2.0, and a community licence with more features | The community licence doesn't let you offer it as a database service |
| Grafana, if you add it | AGPL 3.0 | Matters if you change it and offer it to others |

A production system usually needs more than one broker node, so with EMQX
**expect to need the commercial licence.** The alternatives, such as
Mosquitto or a cloud provider's broker, have other limits: the client's
cloud guide says what each can do.

[licences.md](licences.md) lists every Python package and container image
of the demo with its licence.

## 3. Scale

The demo is for a handful of devices. What stops it from growing:

| Limit | What production needs |
|---|---|
| One broker node: when it stops, every device is offline | A cluster or a managed broker |
| One worker | Several, sharing the messages, while each device's messages stay in order |
| **Every publish asks the database for the rules:** the demo has EMQX's caches off, so that a hold works at once | The caches on, and a hold that clears them, also the whole fleet's. Otherwise a held device keeps its rights for up to a minute |
| **While the database is away, the broker refuses every publish:** it can't read its rules, and refuses when in doubt. See below | A standby for the database, and a broker or gateway that holds messages back until it knows the rules, instead of refusing them |
| **Everyone reconnects at once** after an outage. Each connection costs a TLS handshake, a registration and a configuration report | Capacity for the worst minute, not the average one. Test it |
| Every reading is a database row | See the example below |

**What a short outage of the database does.** Seen on 2026-12-29, when a test
stopped it for about half a minute:

- **Readings are lost.** A refusal is final for the client, also with QoS 1. Each Linux
  device, sending about one message a second, lost 23 or 24.
- **Each device that sent something gets a false alarm,** `refused_publish`, which stays until a person closes it.
  None is held for it: the cloud acts by itself only on what a device tries under another's name.
- **Devices may stay away for minutes.** One that loses its connection within a minute
  of a refusal takes it for a decision against it, and waits up to 10 minutes. The broker
  stopped just after the database came back, and three devices chose to wait 7 to 9.5 minutes.

Each part does what it should by itself: a broker in doubt must not let anything
through. lean-iot-gateway acknowledges a message only when it is stored, and its test with the
real client takes the database away for a minute without losing one.

**An example of how fast it grows,** with one message a minute from each
device:

| Devices | Messages a day | Messages a year |
|---|---|---|
| 100 | 144,000 | 53 million |
| 10,000 | 14.4 million | 5.3 billion |
| 1,000,000 | 1.44 billion | 526 billion |

At 100 bytes a message, 10,000 devices make 526 GB a year of content alone,
before indexes and copies.

**One crazy or hostile device can send much more:** the demo's broker lets about 330 KB a second through, 28 GB a day, and only tells
a person ([how](data-model.md#unusual-traffic)). Compare the numbers with what your devices really send, set them for each kind of device,
and watch how full the disk is. Consider a hold without a person for the worst, as
[lean-iot-gateway](https://github.com/mmikki/lean-iot-gateway) does.

## 4. Telemetry and analytics

Two kinds of data, with different needs:

| | Platform | Telemetry |
|---|---|---|
| **What** | Devices, access, configuration, audit | Readings |
| **Size** | Grows with the fleet | Grows with the fleet, the rate and time |
| **Needs** | Transactions: a wrong row can release a device | Cheap storage and large queries |
| **Typical choice** | PostgreSQL | Databricks, Snowflake, BigQuery, or a time-series database |

So the demo keeps them apart, and production can go like this:

```mermaid
flowchart LR
    D["Devices"] --> B["Broker"]
    B -- "registration, configuration,<br/>commands" --> W["Worker"] --> P[("PostgreSQL")]
    B -- "telemetry" --> S["Stream or<br/>object storage"] --> A["Analytics platform,<br/>such as Databricks"]
    P -. "which device is what,<br/>for reports" .-> A
```

EMQX, for example, documents a route to Databricks through Amazon S3. We
haven't tried it.

**Keep the safety rule when you split them:** the broker must refuse
telemetry from a device that isn't released, because the worker no longer
sees it.

## 5. Cost

Work it out for your own fleet, before choosing. `tools/volume.py` turns the
number of devices and their message interval into messages, rows and storage
a month. It gives no prices: put its numbers into your provider's calculator. This is what the bill
usually follows:

| What | Decided by |
|---|---|
| Connections | The number of devices, and whether they stay connected |
| Messages | How often each device sends. Some services count large messages as several |
| Telemetry stored | Message size, how long it is kept, and how many copies |
| Analytics | How often queries and dashboards run, often more than the storage |
| Data transfer | What leaves the cloud, or crosses its regions |
| Licences and support | EMQX above one node, and support contracts |
| People | Running a broker and database yourself around the clock |

**The cheapest message is the one not sent.** Sending every 5 minutes
instead of every minute removes 80% of the telemetry messages. The interval
is part of the device's configuration, so it can be changed after delivery.
Several readings in one message, and short retention for raw data, help too.

A health report each hour adds 24 messages a day for each device, held ones too.
What a product does with them beyond this demo: [health.md](health.md), section 8.

## 6. Software updates

An update can stop every device at once, so this part needs the most care.

| In the demo | For production |
|---|---|
| Both signing keys are in one container on this computer | **In an HSM, apart from each other,** with signing that takes two people and leaves a record. Whoever has a key can write software for every device |
| A few first, then a wait of 10 minutes. Stopped by anything but success, and by a new alarm | **Keep,** with more waves, such as 1, 10, 100, then the rest. Wait hours or days between them: some faults show only later, and a silent device is an alarm only after 36 hours |
| A device's own word that it is installed, and its alarms afterwards | Also compare the updated devices with the others: restarts, errors, telemetry that stops. A small change in many raises no alarm |
| The firmware is in PostgreSQL, given out over MQTT by the piece | Object storage. HTTPS for large images |
| Devices chosen by hand, at any time | Groups, and time windows that suit the devices' users |
| One line of versions, one model | A line for each model or hardware revision |
| One person orders and continues a rollout | Two for a security fix that shuts the older versions out: it can't be undone |

## 7. Missing on purpose

High availability, backups and recovery, monitoring of the platform itself,
single sign-on, several customers, limits on what each device sends, secrets
management, a security review of the back end, data protection rules for
your market, and a process for updating the components.
