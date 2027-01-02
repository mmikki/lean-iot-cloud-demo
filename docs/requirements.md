# Requirements

Status: agreed by the owner on 2026-12-24. Steps 1 to 3 are built, and
of step 4 the firmware in QEMU and software updates. Of step 5, the cloud's
side is built.
The numbered requirements are the plan for the first version, which is
steps 1 to 3.

## 1. Purpose

An integrator who considers lean-c-iot-client can read its
[cloud guide](https://github.com/mmikki/lean-c-iot-client/blob/main/docs/cloud-guide.md),
but has nothing to run. This project gives them a cloud that does what the
guide says, small enough to read, working with the real client.

It succeeds when an integrator can:

1. start everything with one command, and see a device register, be
   released, send telemetry and answer a command;
2. find the code behind each duty in the cloud guide, and the test that
   shows it works;
3. see which parts to replace for their own product, and what to decide
   about licences, scale and cost before they do.

**It must not be mistaken for a product.** The third point matters as much
as the first two.

## 2. Scope

| In | Out |
|---|---|
| EMQX, one node | A broker cluster, high availability |
| PostgreSQL, for the platform's data and the demo's telemetry | A real analytics platform (production.md says where one connects) |
| A back end in Python, with simple web pages | A separate front-end application |
| Simulated devices: the client's Linux reference application, and its firmware in QEMU | Real hardware |
| Three operator roles, made at the first start | User management, single sign-on, several customers |
| One computer, with containers | Kubernetes, cloud deployment |

## 3. Steps

Each step ends with something that can be shown.

| Step | What can be shown |
|---|---|
| **1. One thin path** | A device registers and is held. An operator releases it. Its telemetry appears, and a command gets its reply |
| **2. Configuration** | A setting is changed and applied. A local edit shows as drift, and a conflict is resolved |
| **3. Security operations** | A device is held, shut out and let in again. A clone and an unknown device raise alarms |
| **4. Later, each when wanted** | The firmware in QEMU (built), software updates (built, [the design](software-updates.md)), the health report (built, [the design](health.md)), an example of telemetry leaving for an analytics platform, AWS IoT Core |
| **5. A site behind one gateway** | Boards that reach the cloud only through a Linux gateway ([the design](site.md)). Built, with a store that keeps the readings while the link is cut |

**The first version is steps 1 to 3.** It is developed in a local repository until
then; publishing it is the owner's decision.

In step 1 the reference application's telemetry is off until its
configuration turns it on. So step 1 sends one fixed configuration, and
step 2 makes configuration a feature.

## 4. Requirements

M: must. S: should.

### Clearly a demo

| ID | | Step | Requirement |
|---|---|---|---|
| DEMO-1 | M | 1 | The README opens with the warning, before anything else. |
| DEMO-2 | M | 1 | Every web page shows a banner that this is a demo and not for production, with a link to production.md. |
| DEMO-3 | M | 1 | The start command prints the same warning, with the licence notes for EMQX. |
| DEMO-4 | M | 1 | production.md covers licences, scale, cost and what is missing. A release isn't made until it matches what the release contains. |
| DEMO-5 | M | 1 | Everything listens on this computer only, unless changed on purpose. |
| DEMO-6 | S | 2 | A calculator turns a fleet's size and message rates into messages, connections and storage a month. It gives volumes, not prices: prices change, and depend on the contract. |
| DEMO-7 | S | 2 | The demo's own limits are measured and published: messages a second and bytes stored for each message, with the computer they were measured on. |

### Identity and access

| ID | | Step | Requirement |
|---|---|---|---|
| ACC-1 | M | 1 | A demo factory makes a manufacturer's CA and a certificate and key for each device, new for each installation. Nothing secret is in the repository. |
| ACC-2 | M | 1 | The broker takes a device's identity from its certificate only, and ties the client ID to it. |
| ACC-3 | M | 1 | Every device is limited until released, enforced by the broker. |
| ACC-4 | M | 1 | What no rule allows is denied, also when the database doesn't answer. |
| ACC-5 | M | 1 | The back end connects on its own listener, with a certificate from another CA. No device certificate, whatever its name, can give the back end's rights. |
| ACC-6 | M | 1 | Releasing takes another role than changing a configuration or sending a command. |
| ACC-7 | M | 3 | Holding a device narrows its access and ends its session. Shutting out refuses its next connection. Both can be undone. |
| ACC-8 | M | 3 | No operation revokes a certificate or does anything else that can't be undone. |
| ACC-9 | M | 4 | Many devices can be held, released, shut out or let in again together, at a pace. Holding and shutting out count for all of them at once, and only the ends of their connections are spread out. The newest word on a device wins. |
| ACC-10 | M | 4 | The broker's and the worker's certificates live for 30 days and are renewed by themselves with a new key, without ending a connection. A late renewal raises an alarm. Only what renews them holds the platform CA's key, and it has no network. |
| ACC-11 | M | 4 | A device that tries to publish or to listen as another is held without a person, and shut out if it goes on. One that registers as another is held. No more than 10 devices in an hour, and not for anything a healthy device can do, also when a part of the cloud is away. Only a person lets it go again, one device at a time. It can be turned off. |
| ACC-12 | M | 4 | The devices trust two platform CAs from the start, and nothing that runs has the second one's key. One command moves the cloud to it: every device comes back, and the broker and the worker accept nothing from the first CA any more. An interrupted switch is finished by the next start, and none goes back. |
| ACC-13 | M | 4 | After that a signed release, which can't be undone, takes the first CA out of the boards: whoever has its key can't pose as the cloud to them any more. No release can drop the CA that is in use. The page counts who trusts the stolen CA, who doesn't, and for whom it can't tell. |
| ACC-14 | M | 4 | The whole fleet can be held with one switch. It counts for every device within seconds, whatever their number and also while the worker is away, and no device or rollout goes on past it. Connections stay up, and configuration, restarts and updates already sent still get through, except to the devices behind a gateway. It takes a reason, and is asked once more. Lifting it takes the right to release, and gives each device what it had before. Both are in the audit, and every page says that the fleet is held. |

### Sites

The devices of a site reach the cloud through its gateway: [site.md](site.md).

| ID | | Step | Requirement |
|---|---|---|---|
| SITE-1 | M | 5 | A gateway speaks only for the devices of its own site, as the cloud's database has them. Anything else is dropped and raises an alarm. |
| SITE-2 | M | 5 | The cloud holds, releases and shuts out a site's device as any other. A hold counts at once, whatever the site does. |
| SITE-3 | M | 5 | A site's device is told `stored` only after its site says that it uses a list in which the device is released. |
| SITE-4 | M | 5 | The cloud makes the list of each site, and only a releaser can move a device to a site or away from one. |
| SITE-5 | M | 5 | A site that uses another list than ours, or says nothing any more, raises an alarm. |
| SITE-6 | M | 5 | The site's own broker lets each device use only its own topics, and only what the last list allows, also without the gateway or the cloud. |
| SITE-7 | M | 5 | The devices of the site have no way to the cloud but its gateway, and talk to no other gateway. |
| SITE-8 | M | 5 | The page shows who waits at a site's door, and a releaser adds a device to the site or takes it away there. |
| SITE-9 | M | 5 | The page shows which devices of a site haven't been there for five minutes. A message of theirs that the site's broker refuses raises an alarm. |
| SITE-10 | M | 5 | The cloud takes a site's readings in batches, counts each once by what its device was at the reading's time, and confirms only what it has stored. |
| SITE-11 | M | 5 | While a site has no link to the cloud, its store keeps the readings on a disk. Afterwards none is missing, and a new device needn't wait for them. |
| SITE-12 | M | 5 | The cloud lets the store take over only when the site says that it uses it, and an operator can go back from afar. |
| SITE-13 | M | 5 | While an operator has a site live, its new readings are in the cloud within two seconds, also while a backlog comes in. It ends by itself after an hour at most. |

### Registration, commands and telemetry

| ID | | Step | Requirement |
|---|---|---|---|
| REG-1 | M | 1 | A registration is stored before it is answered. A resent one stores nothing new. |
| REG-2 | M | 1 | A registration whose serial number doesn't match its topic is refused, and raises an alarm. |
| REG-3 | M | 4 | A device that hasn't been connected for 36 hours, or whose checks have stopped for as long, raises an alarm. Many at once raise one, and our own outage none. |
| CMD-1 | M | 1 | A command goes only to a device whose current registration is answered `stored`, and has an ID and an expiry. |
| CMD-2 | M | 1 | An unanswered command is sent again with the same ID until it is answered or expires. The operator sees which. |
| CMD-3 | M | 4 | A device gets only so many commands, restarts and updates in a time, and so does the fleet from one operator. The database keeps to it, whatever the web part does. Nothing else can use up what makes a device safer: a hold and a shutting out have no limit, and the command that switches off is counted apart. |
| CMD-4 | M | 4 | A device that refuses commands as too many raises an alarm, and gets its other commands a minute later. |
| CMD-5 | M | 4 | An operator who wants to send or change more than one operator may raises an alarm that names them. |
| CMD-6 | M | 4 | A rollout waits after its first devices, and stops by itself on a new alarm on a device that it has updated, or on one about the whole fleet, while it can still spare a device. Whoever continues it leaves that device out. |
| TEL-1 | M | 1 | Telemetry from a released device is stored and shown on a small chart. |
| TEL-2 | M | 1 | Telemetry has its own tables and its own code interface, so an integrator can send it elsewhere without touching the platform's part. |
| TEL-3 | M | 1 | Telemetry is deleted after a set time, 7 days by default. |

### The health report and restarts

| ID | | Step | Requirement |
|---|---|---|---|
| HLT-1 | M | 4 | A device's report is checked, stored and shown, also a held device's. It never changes the device's access. |
| HLT-2 | M | 4 | A device that is connected and does no work, one that reports a problem, and one that stops reporting each raise an alarm. A person closes it. |
| HLT-3 | M | 4 | A report from a newer device, with names we don't know, is taken. A known one must be right. |
| HLT-4 | M | 4 | A command makes a device ill and well again. What is simulated says so. |
| HLT-5 | M | 4 | Each restart that a device tells of is counted once. Several in a day that nobody asked for raise an alarm, and many devices with them raise one about the fleet. The page shows them by reason and version. |
| HLT-6 | M | 4 | A device that sends much more than a healthy one, for minutes or in a day, raises an alarm, and so does one that sends before it has registered. The broker refuses a flood. A healthy gateway that catches up after an outage, and an update, do neither. |

### Configuration

| ID | | Step | Requirement |
|---|---|---|---|
| CFG-1 | M | 2 | Implements the reconciled model as the cloud guide's section 4 says, and keeps its state in the database across a restart. |
| CFG-2 | M | 2 | Passes the scenarios of the client's proof of concept, so the two can't drift apart. |
| CFG-3 | M | 2 | Shows drift, conflicts and rejected changes, and lets an operator resolve them. A rejected change is never sent again by itself. |
| CFG-4 | M | 4 | A domain is changed only so often, below what the device takes, and one operator changes only so many of all devices. The operator is told until when to wait. The empty map, which is off, is always taken. The database keeps to it, whatever the web part does. |
| CFG-5 | M | 4 | The operator sees since when a device hasn't taken a change. A connected device that hasn't for 15 minutes raises an alarm. If the device says that it takes no more for now, the page says what that means. |

### Operation

| ID | | Step | Requirement |
|---|---|---|---|
| OPS-1 | M | 1 | One command starts everything, and one removes it all. |
| OPS-2 | M | 1 | Each operator action is recorded: who, what, when and the result. |
| OPS-3 | M | 1 | What a device sends is untrusted input: checked against its schema, limited in size, and escaped on every page. |
| OPS-4 | M | 3 | Alarms for unknown devices, clones, refused publishes and devices that keep reconnecting. |

### Evidence

| ID | | Step | Requirement |
|---|---|---|---|
| EVD-1 | M | 1 | The tests run the real client, from a pinned release, against the real broker and database. |
| EVD-2 | M | 1 | A table links each duty in the cloud guide's section 1 to its code and its test, or says that the demo doesn't do it. |
| EVD-3 | M | 1 | Attacks have tests: a device that publishes as another, skips its release, or calls itself the back end. |

## 5. Agreed by the owner on 2026-12-24

| Question | Answer |
|---|---|
| Name | `lean-iot-cloud-demo`: "demo" in the name is itself a warning |
| The client | A pinned release: 0.5.0 then, 0.6.0 from 2026-12-26, 0.7.0 from 2026-12-28, 0.8.0 from 2026-12-29, 0.9.0 from 2026-12-30, 0.11.0 from 2026-12-31, 0.12.0 since 2027-01-01 |
| Start | A Compose file, tested with Podman |
| Licence | Apache 2.0. It covers this code only, not EMQX |
| Way of working | The APIs, the data model and the architecture first. Then local work until the first version is ready |
