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

Beside them, with no lines drawn: `maintenance_order`, a device's updates and restarts; `rollout`, an update of one or more devices, with `rollout_device`, those devices in their order, and `rollout_decision`, what a maintainer chose when it stopped; `batch`, a change of many devices' access, with `batch_device`, those devices in their order; `release` and `release_file`, the signed firmware, one file for each place in a device's flash; `alarm`, what people must see; `audit`,
who did what; `presence`, connections and takeovers for the alarms, kept for a day; `worker`, its sign of life, and since when it hears the devices; `telemetry.reading`; and `telemetry.health_report`, the newest 1,000 of each device
([health.md](health.md)). `device.health` is what the newest one says in one word.

**When a device is quiet** ([quiet.py](../demo/quiet.py)): it hasn't been connected for 36 hours, or it is released and connected, has
sent a check before, and since then neither a check nor a registration came for 36 hours. A registration counts, because the client
puts its next check off after each answer. `device.quiet_at` remembers that a person was told: an alarm that is closed doesn't come
again for the same silence.

**A device at a site** ([site.md](site.md)) comes by its site's gateway. `registration.via` of its newest registration is the way
back to it, for everything we send. Its `online` follows the gateway's: nobody tells the cloud whether the device itself is
connected. `device.unlisted_at` is when a list took its release back at the site, so that an older word of the site doesn't count.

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
| What each change number stood for | `config_base` |
| The contents, each stored once for the whole fleet | `config_content`, by hash |
| The storage's lives, and local edits | `config_life`, `config_edit` |

**`base_known` keeps two cases apart** that look alike: no record because the
factory left the domain empty, and records that we lost. The first is in
order, and the second needs a person.

## 5. Rules the database keeps

Not only the code: a mistake in the code can't break these.

| Rule | How |
|---|---|
| No serial number can hold `+`, `#` or `/`, which would widen a topic | The type `platform.serial`, and again in `broker.rules()` |
| A resent registration is stored once | Unique device and `req` |
| Only an operator with `release` can ask for a release, a block or an unblock, also of many devices | A trigger |
| Only an operator with `release` can ask to move a device to a site or away from one | The same trigger. Neither the web part nor the worker can make a site |
| A gateway always has a site, and no device at a site is called `site` | Two checks |
| Only a release or a letting in again can be ended halfway | A check. A hold counts for all its devices from the beginning |
| One open alarm for each device and kind, counted | A unique index |
| The audit can't be changed or deleted by the worker or the web part | They have no permission to |
| The web part can't change a device's access | It may only add a request or a batch |
| EMQX's user sees no table | It may call one function |
| Only an operator with `maintain` can order an update or a restart, and a device has one open order | A trigger, and a unique index |
| No update without a rollout, and only the worker can order one | A check, and permissions on the columns |
| An update with no way back needs an order that says so | A trigger compares the security counters |
| A release can't be changed or deleted, nor added by the worker or the web part | Only the publisher's user may add one, and no user may more |
| A release is always in the audit | A trigger. The publisher can't write there itself |
| A stored file is the one whose hash is stored | A check |

**What this doesn't stop:** somebody who controls the web process can act as
any operator, because the web part tells the database who is asking. A
production system needs a stronger tie, such as the identity provider's
signed token checked by whoever does the work.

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
| Readings | 7 days, a setting |
| Registrations | The newest 20 for each device |
| Answered and expired commands, closed alarms | 30 days |
| Finished batches | 1 year |
| Finished rollouts with their orders, and finished restarts | 1 year |
| Audit, releases | Not deleted by the demo |
