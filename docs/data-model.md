# Data model

Status: designed and tested on 2026-12-24. The tables themselves, with
every column and permission, are in [db/schema.sql](../db/schema.sql). This
page says what they mean and why they are so.

> **For demonstration only.** In production, PostgreSQL may well stay for the
> `platform` part. The `telemetry` part usually moves to an analytics
> platform ([production.md](production.md), section 4).

## 1. Three schemas

| Schema | Holds | Read and written by |
|---|---|---|
| `platform` | Devices, what is decided about them, and who decided | The worker and the web part |
| `telemetry` | Readings and health reports | The worker writes, the web part reads |
| `broker` | One function: what may this client do? | EMQX, and nothing else |

`telemetry` doesn't refer to `platform`. The serial number is the only link,
so the readings can move elsewhere without changing the rest.

## 2. The tables

```mermaid
erDiagram
    device ||--o{ registration : "sends"
    device ||--o{ request : "is asked for"
    device ||--o{ command : "gets"
    site ||--o{ device : "has"
    device ||--o| site_state : "says, as a gateway"
    device ||--o{ config_domain : "has"
    device ||--o{ config_life : "has had"
    config_domain ||--o{ config_base : "was given"
    config_domain }o--o| config_content : "shall have"
    config_life ||--o{ config_edit : "tells of"
    operator ||--o{ request : "asks"
    operator ||--o{ command : "sends"
    operator ||--o{ session : "is signed in by"
    device {
        serial serial PK
        boolean expected
        access access "limited, released, blocked"
        boolean online
        timestamptz away_at "since when it isn't"
        timestamptz check_at "its last check"
        serial site "NULL: it comes directly"
        boolean gateway "speaks for its site's devices"
    }
    registration {
        text req "unique for the device"
        jsonb body
        text answer "stored, hold, refused"
        serial via "the gateway it came by, or NULL"
    }
    request {
        kind kind "release, hold, block, ..."
        text state "waiting, done, failed"
    }
    command {
        uuid id
        jsonb body
        text state "waiting, sent, answered, expired"
        timestamptz expires_at
    }
    config_domain {
        text domain
        text status
        jsonb reported
        bytea desired_hash
        bigint pending_n
    }
```

Beside them, with no lines drawn: `maintenance_order`, a device's updates and restarts; `rollout`, an update of one or more devices, with `rollout_device`, those devices in their order, and `rollout_decision`, what a maintainer chose when it stopped; `fleet_hold`, each time that the whole fleet was held; `batch`, a change of many devices' access, with `batch_device`, those devices in their order; `release` and `release_file`, the signed firmware, one file for each kind of device and place in its flash; `ca` and `firmware_ca`, the CAs and which version trusts which, from which the view `device_ca` says who trusts whom; `alarm`, what people must see; `audit`,
who did what; `presence`, connections and takeovers for the alarms, kept for a day; `restart`, the devices' starts, kept for a day; `traffic`, how much each device sent today; `worker`, its sign of life, and since when it hears the devices; `telemetry.reading`; `telemetry.site_reading`, the names of those that came in a site's batches; and `telemetry.health_report`, the newest 1,000 of each device
([health.md](health.md)). `device.health` is what the newest one says in one word.

**When a device is quiet** ([quiet.py](../demo/quiet.py)): it hasn't been connected for 36 hours, or it is released and connected, has
sent a check before, and since then neither a check nor a registration came for 36 hours. A registration counts, because the client
puts its next check off after each answer. `device.quiet_at` remembers that a person was told: an alarm that is closed doesn't come
again for the same silence.

**A device at a site** ([site.md](site.md)) comes by its site's gateway. `registration.via` of its newest registration is the
way back to it, for everything we send. Its `online` follows the gateway's. Which devices haven't been at the site for five
minutes is in `site_state.body`, and changes nothing here. `device.unlisted_at` is when a list took its release back at the
site, so that an older word of the site doesn't count. `device_time` has at which site a device was, and whether it was released, from when
until when, written by a trigger. A reading that comes in a batch after an outage counts by that. Its `telemetry.reading.at` is the time
at its gateway, and `received_at` is ours. For all others, the two are the same.

### Restarts

[restarts.py](../demo/restarts.py) counts them. A device says at each registration why it started last, also when it only lost its
connection. So a start is counted when one of these shows it, and once:

| What shows it | Which devices |
|---|---|
| Its number of starts, `boot.count`, has grown | Those that count them. Also finds those that never got as far as to register |
| `monitor` has changed: it restarted itself, as nobody had answered it for days. Here this is the reason `silence` | The client's reference applications |
| `boot.reason` is another than before | All that know it |
| Its health report's `uptime_s` is too small for it to have gone on | Those with the health report, and no number of starts |

`watchdog`, `fault` and `silence` are the faulty ones: nobody asked for them. Three from one device in a day are the alarm `restarts`. More
than 10 devices with one in a day are `many_restarts`: a bad version, or a cloud that didn't answer. A site counts as one device there, as we
have only its gateway's word.

**What it can't see:**

- **Two starts for the same reason** of a device that doesn't count them and has no health report.
- **A new version that hangs at once,** on the emulated boards: it can't note anything, so the old one comes back and says `reset`. The
  update's result `went_back` tells it, and stops the rollout.

### Unusual traffic

[traffic.py](../demo/traffic.py) adds up what each device sends, once a minute. All of it counts, also what isn't valid.

| Alarm | When | A site's gateway |
|---|---|---|
| `traffic_rate` | Over 5 messages or 16 KB a second, in each of 10 minutes in a row. "Over" after one calm minute | 5 times as much |
| `traffic_day` | Over 50 MB in a day, by UTC | 5 times as much |
| `unregistered` | It was connected for a minute, hasn't registered, and sends a reading, an event, a reply, a check or something for another device | The same |

The client lets its application send 10 messages and 32 KB a second without end, so a loop there raises the first one. What comes
through a gateway counts for the gateway and for the device behind it: so the crazy one is named. The pieces of an update that we ordered
don't count.

**They are alarms only.** A person decides, and holds the device on its page. Like any alarm, one on a device that a rollout has
just updated stops the rollout.

**The broker's own limit** is for each connection, and far above: 50 messages and 128 KB a second, and once a minute up to 3,000
messages and 12 MB more, which a gateway needs after an outage. So about 100 messages or 330 KB a second can go on (measured: 91, and 290 KB). What is beyond it is **lost,
not slowed down:** EMQX refuses a message with "quota exceeded" (0x97), and drops one with QoS 0 without a word. Its website says
that it pauses the connection; 6.3.3 doesn't, and its own description in the image agrees. A device with the client's default limits never
gets there. If yours may send more, raise the broker's limit first.

**What they can't see:**

- **A hostile device that stays just below:** 5 messages a second, or 50 MB in a day.
- **One that has an order for an update** and asks for pieces without end, until the order's time is over, 90 minutes at most.
- **One that sends within its first minute and then registers.** It may be an old message, which devices of release 0.7.0 or
  earlier send too soon.
- **Many connections without a valid certificate.** They end at the broker, before anybody has a name.

All of it is the device's own word, so more than 10 devices in hostile hands can raise the fleet's alarm, and so stop a rollout until somebody
continues it.

## 3. A device's access

```mermaid
stateDiagram-v2
    [*] --> limited: first seen, or told of by the factory
    limited --> released: release
    released --> limited: hold
    limited --> blocked: block
    released --> blocked: block
    blocked --> limited: unblock
```

- **`device.access` is the one truth.** EMQX reads it through
  `broker.rules()` at each publish and subscription.
- **Leaving `blocked` leads to `limited`,** never straight back to `released`.
- **EMQX's ban list is a copy** of the blocked devices, so that they are
  refused at the connection. The worker compares the two at its start and
  every minute, and the database wins.
- **The newest word wins.** `device.access_asked` is when the present access was asked for, not when it was carried out. An
  older release that comes to its turn later is refused, so it can't undo a newer hold.
- **Many at once, at a pace** ([batches.py](../demo/batches.py)). To hold or to shut out, the order matters. Each connected
  device is told `hold`, and stops sending. A second later `device.access` changes for all of them, in one transaction. Then
  their connections end, a few a second. A device whose message is refused, and whose connection then ends, would stay away for
  up to 10 minutes.
- **The whole fleet** ([fleet.py](../demo/fleet.py)) has a switch of its own, the newest row of `fleet_hold`. While it is on,
  `broker.rules()` gives a released device a limited one's rights, from two seconds after it was asked for. In those two seconds
  the worker tells the connected devices `hold`, so that they stop by themselves. Their connections stay up. `device.access`
  doesn't change, so afterwards each device has what it had before. It may change meanwhile, and that counts then.
  - Nobody gets `stored` or a command. A site's list has no released device. Each rollout stops, once: whoever continues one
    meanwhile, such as the repair, may.
  - After the lifting the connected ones are told `stored` a few a second, the gateways first. One that isn't connected is told
    when it registers.
  - **Without the worker** the hold counts, but nobody tells the devices. They go on sending, and are refused. What they send then
    is lost, and is no alarm. One that also loses its connection within a minute of a refusal stays away for up to 10 minutes.
- **Held without a person** ([watch.py](../demo/watch.py)): a device is a suspect if the last of `held_by_itself`,
  `shut_out_by_itself`, `release_done` and `unblock_done` in its audit is one of the first two. The audit can't be changed, so
  no other mark is needed. A batch leaves a suspect as it is.
- **A device the database doesn't know is limited too:** it may register,
  which is how we learn of it.

## 4. Configuration

The logic is the client's proof of concept, unchanged, in `recon/`. It works on
one device's record in memory. The tables hold that record:

| In the proof of concept | Here |
|---|---|
| What the device last reported, and its status | `config_domain`: `reported`, `status`, `seq` |
| What we want it to have | `config_domain`: `desired_schema`, `desired_hash` |
| The change on its way | `config_domain`: `pending_n`, `pending_expect`, `pending_msg` |
| Nothing: this is only here. Since when the device hasn't taken a change, and whether a person was told | `config_domain`: `waits_since`, `waits_told` |
| What each change number stood for | `config_base` |
| The contents, each stored once for the whole fleet | `config_content`, by hash |
| The storage's lives, and local edits | `config_life`, `config_edit` |

**`base_known` keeps two cases apart** that look alike: no record because the
factory left the domain empty, and records that we lost. The first is in
order, and the second needs a person.

**When a device doesn't take a change** ([changes.py](../demo/changes.py)), it doesn't say so. It drops one too many without an answer,
and a change can also get lost, or meet storage that takes no writes. The operator isn't left to guess:

- The device's page says since when a change waits, and the API has it as `waits_since`. The change goes again until the device takes it.
- A connected device that hasn't taken one for 15 minutes (`CHANGE_WAITS_S`) raises the alarm `change_waits`. It names all the domains
  that wait, and says when it is over. One that a person closed doesn't come again for the same wait.
- The device itself says that it drops changes, with the problem `config_waits` in its health report, usually within 5 minutes. The
  page says beside the change what that means: too many came, and somebody must find out who sends them. Once they stop, ours
  arrives by itself within 10 minutes.
- A new connection doesn't begin the wait anew, nor does another change that is asked for meanwhile. A device that has just come back
  gets a minute first.

## 5. Rules the database keeps

Not only the code: a mistake in the code can't break these.

| Rule | How |
|---|---|
| No serial number can hold `+`, `#` or `/`, which would widen a topic | The type `platform.serial`, and again in `broker.rules()` |
| A resent registration is stored once | Unique device and `req` |
| Only an operator with `release` can ask for a release, a block or an unblock, also of many devices | A trigger |
| Only an operator with `release` can ask to move a device to a site or away from one | The same trigger. Neither the web part nor the worker can make a site. Whether its readings come from its store (`site.by_store`), and until when they come within a second (`site.live_until`), is the worker's to change, for an operator with `operate` |
| A gateway always has a site, and no device at a site is called `site` | Two checks |
| Only a release or a letting in again can be ended halfway | A check. A hold counts for all its devices from the beginning |
| Only an operator with `operate` can hold the whole fleet, and only one with `release` can lift that. Both are in the audit | Triggers. A hold that was lifted stays so, and one is in force at a time: a unique index |
| One open alarm for each device and kind, counted. `began_at` is later than `opened_at` if it was over and came back | A unique index |
| The audit can't be changed or deleted by the worker or the web part | They have no permission to |
| The web part can't change a device's access | It may only add a request or a batch |
| EMQX's user sees no table | It may call one function |
| Only an operator with `maintain` can order an update or a restart, and a device has one open order | A trigger, and a unique index |
| No update without a rollout, and only the worker can order one | A check, and permissions on the columns |
| Only the worker moves a rollout on, and it runs in its maker's name until somebody continues it | Permissions on the columns, and a check |
| An update with no way back needs an order that says so | A trigger compares the security counters |
| A device gets only so many commands, restarts and updates, and so does the fleet from one operator | A trigger counts what is there already, one after the other: [below](#how-much-may-be-sent-down) |
| A domain of a device's configuration is changed only so often, and one operator changes only so many of all devices | A trigger, in the same way |
| Others are told of an operator who wants to send more than that | A trigger on the audit makes the alarm. The web part can't |
| A release can't be changed or deleted, nor added by the worker or the web part | Only the publisher's user may add one, and no user may more |
| A release is always in the audit | A trigger. The publisher can't write there itself |
| A CA that was stolen stays so, and is in the audit | A trigger |
| A stored file is the one whose hash is stored | A check |

**What this doesn't stop:** somebody who controls the web process can act as
any operator, because the web part tells the database who is asking. A
production system needs a stronger tie, such as the identity provider's
signed token checked by whoever does the work. They are still held to what all
operators together may send, but can keep that out of the audit, and then there
is no alarm. Whoever controls the worker isn't, as it talks to
the broker itself: then only the device's own limits are left.

### How much may be sent down

A device protects itself, and obeys only so many. A flood to the whole fleet is the cloud's to stop. The numbers are in the table
`platform.sending_limit`, and count for these kinds:

| Kind | To one device, from all operators together | From one operator, to all devices |
|---|---|---|
| `command` | 10 in a minute | 60 in a minute |
| `off`: the command `led` with `on: false`, which is this device's safe state | 10 in a minute | 60 in a minute |
| `restart` | 3 in 3 hours | 20 in an hour |
| `update` | 3 in 18 hours, also one that the worker repeats | |
| `rollout` | | 3 in an hour, each of at most 200 devices |
| `change`, of the configuration | Of one domain: 15 at once, and then one each 10 minutes | 60 in 10 minutes, of all domains together |

- **For a device, what is open counts,** however old it is, and what is over counts until its time has passed. So a device that was
  away doesn't get a day's commands at once. What was never sent doesn't count once it has expired.
- **These are the reference application's numbers, or lower.** So a device that refuses some says that something is wrong. Then there
  is the alarm `commands_refused`, and its other commands wait for a minute.
- **Whoever asks for more gets the answer 429,** which says which limit it was. It is in the audit, once a minute for each operator
  and column of this table.
- **An operator who asks for more than one may send is the alarm `operator_limit`,** with the name. It may be a script with a fault,
  or somebody else with the password. Whoever may operate can close it, also that operator: the audit says who did, and it comes
  again within a minute if they go on.
- **To change a number,** which counts at once:

  ```sh
  podman exec lean-iot-cloud-demo_db_1 psql -U postgres -d demo \
      -c "UPDATE platform.sending_limit SET by_operator = 10 WHERE what = 'rollout'"
  ```

  Of `change`, those for a device are `to_device` and `then_every`.

**Changes of the configuration** wear the device's flash. Since its release 0.11.0 the client takes 20 of a domain at once, then one
each 10 minutes, and drops one too many without an answer. So the cloud refuses first, and says until when to wait.

- **The empty map is always taken.** It is off, or the built-in values. It counts all the same, so the change after it waits for 20
  minutes at most.
- **A decision counts too,** whether it adopts, reverts or replaces. What the worker couldn't do doesn't count, nor does the same
  content asked for twice in a row.
- **A site's list has no limit here.** The worker makes it, also when a device is held, and that must never wait. A gateway's build of
  the client takes 100 changes at once, then one a minute.
- **One operator makes 60 in 10 minutes,** which is faster than anybody does by hand on the page. It buys time to notice a wrong
  change to many devices: it reaches 200 of them in 30 minutes, and 1,000 in 2 hours and 40 minutes. The empty map doesn't count
  here, as whoever may send it may also hold every device.
- **To put a wrong change right counts too.** Whoever has used up the 60 waits for 10 minutes at most. Until then they can hold the
  devices, or send the empty map, and another operator has 60 of their own.
- **For a large fleet this isn't enough.** A rollout of a configuration, to one device first and then to the others, would be better.
  There is one for the software only.
- **Moving a device to another site isn't limited,** though each move changes a site's list. Whoever may do that may also shut out
  every device.

## 6. How the worker writes

1. Each message from a device is handled in **one transaction**, which begins
   by locking the device's row. So one device has one writer, and its
   messages stay in order.
2. The answer goes out **after the commit**. If the worker dies between the
   two, the device asks again, and gets the answer then. So no table of
   outgoing messages is needed.
3. Commands are different, since the device doesn't ask for them. Their row
   says when to try next.

## 7. How long it is kept

| What | Kept |
|---|---|
| Readings, and the names of those that came in batches | 7 days after they came, a setting |
| Where a device of a site was, and when it was released | Not deleted by the demo |
| Registrations | The newest 20 for each device |
| Restarts | 1 day, and at most the newest 100 rows for each device |
| How much a device sent | One row for each device: its last day with traffic |
| Answered and expired commands, closed alarms | 30 days |
| Finished batches | 1 year |
| Finished rollouts with their orders, and finished restarts | 1 year |
| Audit, releases | Not deleted by the demo |
