# Software updates

Status: **agreed by the owner on 2026-12-26** (section 10), and built.

> **For demonstration only,** as everything here: [production.md](production.md).

## 1. What it shall show

An integrator sees a device get new software from this cloud, prove that it
works, and come back by itself when it doesn't. The device's side is
finished and tested in the client. This is the cloud's side, which its
[cloud guide](https://github.com/mmikki/lean-c-iot-client/blob/main/docs/cloud-guide.md)
describes in section 7.

Three things shall be easy to see:

1. A good version reaches one device, then the rest.
2. A version that doesn't work stops at the first device, which runs its old
   software again. The others never get it.
3. A held device can be updated too. It is often the one that needs it.

## 2. The parts

```mermaid
flowchart LR
    subgraph Apart["The maker: no network"]
        K["Signing key"] --> M["Build and sign"]
    end
    M -->|"signed files"| P["Publish,<br/>a one-time part"]
    P --> DB[("PostgreSQL")]
    O["Maintainer"] --> W["Web part"] --> DB
    DB <--> R["Worker"]
    R <-->|"orders, pieces"| E["EMQX"]
    E <--> F["Emulated devices:<br/>boot loader, two places"]
```

| Part | New or changed |
|---|---|
| **The maker** | New. A container without a network. Makes the signing keys at the first start, builds the boot loader with their public halves, and signs releases |
| **Publish** | New. Runs once for each release. Its database user can add a release and nothing else |
| **Worker** | Sends the orders, answers requests for pieces, follows the results |
| **Web part** | Shows releases and updates, and takes the maintainer's requests |
| **Emulated devices** | New. Three devices `FW-0001` to `FW-0003`: the client's reference firmware in QEMU, with its boot loader |

**The cloud never has the signing key.** Whoever takes over the cloud can
choose among signed releases, but can't make one.

## 3. Which devices

**Proposed: the client's firmware in QEMU.** The Linux devices here are
programs in a container. They have no boot loader and no second place to
install to, so an update of them would be pretended.

The firmware does the real thing: it reads its image over MQTT, checks the
signature, restarts on trial and goes back if it must. Tried on 2026-12-26
on the development machine, with the client's own tests against EMQX: a whole update of
the 207 KB image, trial and confirmation included, took **about 20 seconds.**

| Cost | |
|---|---|
| The devices' image | 126 MB more, for QEMU |
| The maker's image | 1.7 GB, for the compiler and the sources. Built once |
| The computer's processor | About 6 % of a core for each device. It was a whole core, until the firmware was built with FreeRTOS's tickless idle |
| Building the firmware | 5 s in full. 1 s with an installation's own keys |
| Entropy | QEMU's board has no source of random numbers, so the firmware takes a seed given at each start. The page and the README must say so |

The Linux devices still get the other maintenance order, a restart.

## 4. Who may do it

| Right | May | Today |
|---|---|---|
| `can_operate` | Commands, configuration, hold | Exists |
| `can_release` | Release, shut out, let in again | Exists |
| **`can_maintain`** | **Order an update or a restart. Continue or end an update that has stopped** | New, with an operator `maintainer` of its own |

It is checked in the same three places as the others: the web part, a
trigger in the database, and the worker.

**Adding a release isn't a right of any operator.** It takes the maker's
command on the computer itself: `./demo.sh release 1.1.0`. The page only
shows what has been added.

## 5. A release

One row for the version, and one file for each place in the device's flash, as
the firmware is built for its address. And that for two kinds of board: whom a board trusts is in its signed
firmware, and a site's boards trust their gateway and not the cloud. Neither kind takes the other's file.

When a release is published, the cloud checks its signature with the public
key, and that the version, the model, the place and the size are what the
files say. The device makes its own check all the same, and that one decides. The
cloud's check finds a mistake before any device is asked. It also reads which CAs the firmware trusts
([production.md](production.md#when-the-platform-cas-key-is-stolen)).

A release is never changed or replaced: another content needs another
version. Each must be newer than those before it, with a counter at least as high.

**A security fix can shut the older versions out for good.** The maker sets that
with a counter in the signed image (`--security-fix`). After the update has been confirmed there is
no way back to them. This is the one thing here that can't be undone, so the
page says it, and the maintainer must confirm it for that release.

## 6. An update

**Every update is a rollout,** also one of a single device. So there is one
way to do it, and it is the careful one.

The maintainer chooses a release, the devices, and how many go first: 1 by
default. Then the rollout waits, 10 minutes by default, for the first ones to show what is wrong with
the version. After that, at most 10 are under way at a time.

```mermaid
stateDiagram-v2
    [*] --> First: ordered
    First --> Watching: every first device says installed
    First --> Stopped: anything else, or an alarm
    Watching --> Rest: the wait is over
    Watching --> Stopped: an alarm
    Rest --> Done: every device says installed
    Rest --> Stopped: anything else, or an alarm
    Stopped --> First: a maintainer continues, before the rest began
    Stopped --> Rest: a maintainer continues, after that
    Stopped --> Ended: a maintainer ends it
```

- **Silence isn't success.** A device that doesn't answer in time stops the
  rollout as one that went back does.
- **Stopping means that no new orders are sent.** One that a device has
  already been sent can't be called back, and the page shows which those are. Orders
  still waiting for their device are taken back.
- **Stopping raises an alarm,** on the device that caused it, with its result. If an alarm about many devices
  stopped it, there is no second one.
- **Continuing leaves the failed devices as they are,** and goes on with the others. If the rest hadn't begun yet, those left of the
  first ones are watched again, for the whole wait.
- **It runs in somebody's name:** whoever ordered it, or continued it last. If they lose
  the right, it stops at the next order.
- **A device that already runs the version, or a newer one, is passed by.**
- **A maintainer may start 3 in an hour, and a device gets 3 updates in 18 hours.** One more is refused, and a rollout
  that comes to such a device stops: [the limits](data-model.md#how-much-may-be-sent-down).

### When an alarm stops it

A version can install well and do harm afterwards. So the rollout also stops, as long as it has a device left to spare, on:

- **A new alarm on a device that runs the version because of this rollout,** of any kind, also if somebody has closed it since. A device
  counts from its trial on.
- **A new alarm about many devices at once,** such as many gone quiet. Not the one about the cloud's own certificates.

What doesn't count: an alarm that was open before the update, unless it was over and came back, and anything on a device that hasn't got the
version yet. Whoever continues has seen the alarm, and leaves that device out. **So one bad device, or one in hostile hands, can stop a
rollout only once.**

**What it can't see:**

- **A fault that takes longer than the wait.** 10 minutes suit a demonstration. A real fleet needs hours or days, and the API takes up to
  7 days. A wait of 0 turns only the waiting off.
- **A device that falls silent.** That is an alarm only after 36 hours, so the wait must be longer than that to catch it.
- **A new problem under an old alarm.** There is one open alarm of a kind for each device. If a device had an open alarm `problem`
  before the update, another problem only adds to it. So look at the open alarms before you begin.
- **Alarms on the devices behind a gateway** that was updated.

### One device's order

```mermaid
stateDiagram-v2
    [*] --> waiting
    waiting --> sent: connected, and registration answered
    waiting --> expired: too late, never sent
    waiting --> cancelled: its rollout stopped
    sent --> taken: it asks for the first piece
    taken --> trial: it runs the new version
    trial --> installed: confirmed
    taken --> went_back
    taken --> refused
    taken --> failed
    taken --> no_word: time is up
    trial --> no_word: time is up
```

A held device can't reply to an order. So every result comes from the
device's **next registration,** which names the order's ID.

| Result | What it means | What the operator is told |
|---|---|---|
| `installed` | Confirmed by the device | Done |
| `went_back` | The new version was tried, and the old one runs | Don't repeat it. Find out why first |
| `refused` | The device found the signature, model or version wrong | The same |
| `failed` | It wasn't read or written | The worker orders it once more by itself, with a new ID. If that fails too, it counts |
| `no_word` | Nothing within 90 minutes. The device's own limits are 60 for reading and 15 for the trial | The device may need a visit |

**The rules for sending:**

1. An order goes out once the device's current registration is answered `stored`
   or `hold`. Never to one that is shut out or refused.
2. It is sent at QoS 1, not retained, with an expiry.
3. It goes again every 30 seconds with the same ID, until the device shows that it has
   it: by asking for the first piece, or in a registration. The device does each ID once.
4. A device has at most one open order. The database keeps this.
5. An update that shuts the device's present version out for good is refused unless the
   order says that this is meant. The database checks it too.
6. A late result still counts: if a device speaks after `no_word`, what it says is shown.

**The registration on trial is answered as any other.** Without an answer
the device takes its new software for cut off, and goes back. So if this
cloud is down during a trial, the device returns to its old version. That is
the safe side, and the update can be ordered again.

### A restart

`{"op":"restart","id":...}` uses the same order, sending rules and right,
without a rollout. It is done when a registration names its ID, and `no_word` after 5 minutes.

## 7. Giving out the pieces

The device asks for 512 bytes at a time, about 400 times for one update:

```text
d2c/FW-0001/fw/get             {"version":"1.1.0","place":"B","at":512,"len":512}
c2d/FW-0001/fw/1.1.0/B/512     the bytes, and nothing else
```

The worker reads that part of the file from the database and publishes it. It
remembers nothing between two questions, and the device asks again for what it
missed. The broker's rules already let a limited device do this.

- **Only a device with an open order for that version gets it.** The image isn't
  encrypted, so it shouldn't be given to any device that asks.
- **What the device asks is a stranger's input:** it is checked against a
  schema, and `len` is limited to 4,096. The version is looked up in a table, and no path
  is ever made from it.

The files are in PostgreSQL, so the demo needs no other storage. In production
they belong in object storage, and large images go over HTTPS.

## 8. What can go wrong

| What | What happens |
|---|---|
| Someone takes over the cloud | They can order any signed release that is newer than the device's, or none. They can't install their own software |
| Someone steals the maintainer's password | The same, through the page, with a record of it in the audit |
| A device asks for another device's release | No answer |
| A device lies about its result | The cloud believes it. A device that has been taken over can always say `installed` |
| A bad version | It stops at the first device. If it installs and then raises an alarm, it stops too, [with limits](#when-an-alarm-stops-it) |
| The worker or the broker stops during the reading | The device asks again, for up to an hour |
| Someone steals the signing key | They can sign for every device. The boot loader has a second public key, so updates can move to a spare. It can't shut the stolen one out. In the demo both keys are on the same computer. In production they are in an HSM, apart |

## 9. What changes

| Where | What |
|---|---|
| Database | Tables `release`, `release_file`, `ca`, `firmware_ca`, `maintenance_order`, `rollout`, `rollout_device` and `rollout_decision`. The right `can_maintain`. A user for publishing. **An existing installation must be reset** |
| API | `GET /releases`; `GET /cas` and `GET /cas/{sha256}/devices`, who trusts which CA; `GET` and `POST /rollouts`, `POST /rollouts/{id}/continue` and `/end`; `GET` and `POST /devices/{serial}/orders`, which lists both kinds and takes only a restart |
| Page | Releases and rollouts, and each device's version and last update |
| Commands | `./demo.sh release 1.1.0`, and with `--broken` one that doesn't start, to show the way back |
| Documents | Requirements, architecture, data model, duties, licences (QEMU is GPL) and production |

**The tests,** with the real firmware: an update in service and one while held, a
version that goes back and stops its rollout, a board that raises an alarm after its update and spares the next, a refused release, and the worker
stopped halfway. With a device simulated by the test, which takes
seconds: every result, silence, lost orders, requests for pieces from the wrong device or with
hostile content, and each right.

### Steps

| Step | What can be shown |
|---|---|
| **a, done** | The emulated devices register, are released, and send telemetry |
| **b, done** | Releases are made, signed, published and listed |
| **c, done** | One device is updated, and one goes back. Restarts |
| **d, done** | Rollouts with a first group, on the page too. The documents for production |

**Found in step a:**

- **The firmware can't read the demo's list of addresses** (A-13), so its container has a
  small name server of its own. A container user may not open its port by default. One
  setting in the Compose file allows it: tried with Podman, not with Docker.
- **The firmware's network stack looks up no name without a dot.** So the broker is also
  `emqx.internal`, in its certificate and in the list.
- **An idle board kept a core busy,** as its idle task never sleeps. A build option
  changes that, without a change to the client.

### Not in it

- Updating the Linux devices.
- Choosing devices by a rule, such as by version or place, and a time window for updates.
- Going back to an older version on purpose. The maker signs the old software again with a
  higher number.

## 10. The owner's answers (2026-12-26)

Yes to all five, as proposed.

| # | Question | Proposed, and agreed |
|---|---|---|
| 1 | Real firmware in QEMU as the devices, at the cost in section 3? | Yes. A simulated device would show the messages but not the way back, which is the point |
| 2 | A third right with an operator of its own? | Yes |
| 3 | Every update a rollout that stops by itself? | Yes. It is the part an integrator most needs to copy. Single orders would save about a step's work and leave the risky way as the example |
| 4 | Signing keys made for each installation, in a part without a network, and releases added only by a command on the computer? | Yes |
| 5 | Restart orders in the same work? | Yes. It is the same path, and it works with the Linux devices too |
