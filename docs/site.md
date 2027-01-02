# A site behind one gateway: the design

**Status:** agreed and built on 2026-12-30, both the cloud's side and the site. The readings come from a store on a disk since 2027-01-02 (sections 4.1 and 5.5), and within a second while somebody is looking (section 5.7).

**For** whoever reads or changes this part of the demo. It carries out two documents of the client, which say why a site has a gateway and what it must do:
[site-gateway.md](https://github.com/mmikki/lean-c-iot-client/blob/v0.12.0/docs/site-gateway.md), the architecture, and
[site-contract.md](https://github.com/mmikki/lean-c-iot-client/blob/v0.12.0/docs/site-contract.md), what the gateway and the cloud send each other. They are called *the architecture* and *the contract* here.

## 1. What it shows

A small site: one Linux gateway, and emulated boards that reach the cloud only through it. The boards run the same program as the others, signed as another model: they trust the gateways' CA in place of the cloud's, and that is in the signed firmware.

**The readings wait on a disk while the link is cut,** and come afterwards with the time that they had at the site. All other messages pass one by one, and aren't kept: an old registration or command would do harm. They don't wait behind the readings either.

| Who | What it is |
|---|---|
| `site-1` | The site. Only an entry in the cloud's database |
| `GW-0001` | Its gateway, with the client's `iotc-ref` and its forwarder |
| `FW-0101`, `FW-0102` | Boards that belong to the site |
| `FW-0103` | A genuine board that somebody plugged in at the site. The cloud hasn't approved it |

A walk through it, on the page **Sites**: release `GW-0001`, then `FW-0101`. Its readings appear, and its way to the cloud is *By GW-0001*. `FW-0103` waits at the door. Add it to the site, and it registers within five minutes, held like any new device.

## 2. The parts

```mermaid
flowchart LR
    subgraph S["The site's network: no way out"]
        B["Site boards<br/>FW-0101 to FW-0103"] -->|mutual TLS| M["Local broker<br/>Mosquitto"]
        P["Site program"]
        D[("Store<br/>on a disk")]
    end
    subgraph C["The cloud's network"]
        G["Gateway<br/>iotc-ref, forwarder"] -->|one mutual TLS connection| E["EMQX"]
        E <--> W["Worker<br/>with the site service"]
    end
    M <-->|"a socket in a file"| G
    P <-->|"the same"| M
    D <-->|"the same"| M
    G -->|"site.cbor"| P
    G -->|"readings.cbor"| D
    D -->|"how it is"| P
```

Four programs, each in a container of its own with its own user and secrets, as the demo's other parts. On a real gateway they would be four services on one computer.

| Part | Does | Can't |
|---|---|---|
| **Local broker** | Meets each board with mutual TLS, and lets it use its own topics only. A small program starts it and reads its log: [site_broker.py](../device/site_broker.py) | Reach the cloud |
| **Gateway** | Carries topics between the local broker and the cloud. Writes the site's list to a file (`--site-dir`) | Be reached from the site's network, or change the local broker's rules |
| **Site program** | Makes the local broker's rules from the list. Reports the site's state. In one file: [site_program.py](../device/site_program.py) | Reach any network |
| **Store** | Keeps the readings on a disk until the cloud has them: [site_store.py](../device/site_store.py) | Reach any network, or read anything but readings |

**The site program must be protected like the gateway itself.** It has no right to a board's messages, but it makes the rules, so whoever takes it over could give itself one.

**The boards have no way to the cloud but this one.** The gateway's part and the local broker share no network, only a socket in a volume. So nothing is routed, and a test shows it.

## 3. Identities

| | |
|---|---|
| **A CA for gateways only** | The boards at the site trust this one, and not the manufacturer's. Otherwise a sensor's certificate could pass for a gateway's |
| **The gateway's certificate is used twice:** to the cloud, and as the local broker's | It has the DNS name `gw-0001.gw.demo.internal`, and may be used as a client and as a server |
| **Each board expects that name** | A setting of the board (`TAG_SERVER_NAME`, new in the client's release 0.9.0). Another genuine gateway is refused |
| **EMQX trusts the gateways' CA too,** on the devices' listener | A gateway is a device like any other there: limited until a releaser releases it |

**The two CAs must not sign each other's names.** EMQX trusts both on one listener, and doesn't tell the cloud which of them it was. A gateway's name from the manufacturer's CA would be taken for the gateway.

**The names of the gateway's own two programs at the local broker can't be guessed.** A board is named there by its certificate, and gets what that name has. So these two names have a random part, and begin with a character that no serial number begins with.

**A shortcut that must be said:** the gateway's key is in a software token for `iotc-ref`, and in a file for Mosquitto. On a real gateway it is in the TPM only.

## 4. At the site

**The rules come from the list and nothing else.** The local broker starts without any ([site.conf](../broker/site.conf)), so it lets nobody do anything. The site program reads `site.cbor`, and gives each board on it a role of its own:

| The list says | The local broker | Its connection |
|---|---|---|
| `{}` | Registration, configuration, health and firmware only | Goes on for a board that is new here, as it asks again by itself. Ended once for one that had more before, so that it registers again and hears `hold` |
| `released` | All its own topics | Goes on |
| Not there | Nothing: it can say nothing and hear nothing | Ended when it is taken off the list |

- **Mosquitto's own plugin does it,** *dynamic security*, by messages from the site program. No restart, and only the board concerned loses its connection.
- **A board that isn't on the list can still connect,** as Mosquitto accepts the certificate before the plugin is asked. It is mute and deaf then. The contract says so too (section 5.5).
- **Its subscriptions are granted all the same,** and nothing is delivered. A refused one keeps the client from registering for ten minutes, by its own rules. So a board that was plugged in too early would wait that long after its approval. Now it sends its registration again and again, at most five minutes apart, and the first one after the approval counts.
- **The last list outlives everything:** the gateway's storage, the site program and the broker. After any restart the site program gives the broker the rules again. A list that can't be read changes nothing.
- **Who comes and goes, and whose messages are refused,** is in the broker's log. Mosquitto names a refused message only at the level `debug`, which never gets to its topics below `$SYS`. So `site_broker.py` reads the whole log beside the broker, and leaves what it adds up to in a file next to the socket. The debug lines go no further.
- **The site program remembers who was there,** in a file of its own. A new start of the program or of the broker makes nobody look new, or gone.

**What the site's state says**, besides the list in use (the contract, section 6):

| Field | Here |
|---|---|
| `connected` | How many of the site's devices are connected to the local broker |
| `refused` | Who is at the door |
| `away` | Which devices of the site haven't been there for five minutes: those that never came first, then the longest away |
| `denied` | How many messages of the site's devices the local broker refused since the program started, and whose the last were. One that isn't on the list is at the door, and isn't counted here |

A state goes at once when somebody comes or goes, when one has been away for five minutes, and when a device has a message refused for the first time. Otherwise it goes every 15 minutes.

**A message that is refused before its device's rule is in place is no fault.** After a restart of the local broker, a board can be back before the site program has given the broker the list, and one that is just being held may have a reading on its way. So a refusal counts only from a second after the device's last new rule. Without this, each power cut would raise an alarm about healthy boards.

**A real gateway with much traffic needs another way than the debug log,** as that has several lines for each message. A plugin of its own in the broker could count.

### 4.1 The store

It does what section 4 of the contract says, in one file: [site_store.py](../device/site_store.py). It keeps the readings in SQLite.

- **On the disk first.** The local broker may forget a reading only when the store has written it. What comes within a tenth of a second is written at once, as a disk wears out by writes.
- **Which readings, and how long each waits for others,** is the cloud's word: the domain `readings` on the gateway. The demo says a minute for telemetry (`SITE_WAIT_S`), and a quarter of a second for events and while the site is live (section 5.7). On a link that costs money, ten minutes would save more messages.
- **New readings first.** There are three queues, and the store always sends from the first that has something: the new ones, those of the last hour that are late, and the older ones. So after an outage a new reading passes the backlog, and so does an event.
- **The link must not fill,** or a new reading waits in the modem behind old ones. At first 14,000 bytes may be on their way, and late and old readings may be half of them. An answer within a second allows 1,000 more, up to 56,000. A slower one halves them, down to 4,000. Where the quickest answer of the last ten minutes took over half a second, as over a satellite, twice that counts in place of the second. A batch without an answer for 10 seconds isn't counted any more.
- **At most 16,000 bytes in a batch and 4 batches on their way.** So a new board's registration always has room.
- **No answer:** the same bytes again after 30 s, then after twice as long each time, up to 15 minutes. If nobody at the site took the batch, as while the gateway starts, it goes again after a second.
- **One that the cloud never answers, while it answers others,** is split in two, again and again. The reading at fault is then set aside, and the rest goes on.
- **When it is full** (`STORE_MB`, 64 unless told otherwise), the oldest readings go: those of the device that takes the most space. Events go only when nothing else is left. The cloud gets the alarm `readings_lost`.
- **A damaged file is put aside,** and a new store begins. What was in it doesn't come any more, and the cloud isn't told how much that was.

**What can still be lost:** what the local broker has in its memory when the power fails, normally a fraction of a second of readings. And while the store stands still, the broker keeps 10,000 messages for it. What comes beyond is dropped and nobody counts it: the board has its acknowledgement already. The cloud gets the alarm `no_store` after about two minutes.

**A reading can count twice** if a board doesn't hear the local broker's acknowledgement, as when its own connection ends just then. It sends the reading again, and the store can't tell that from a new one.

**The forwarder still hears the readings at the local broker,** and drops them, as it has no rule for them. The contract would rather not let it have them at all. Here it may, so that the cloud can go back to one by one from afar.

## 5. In the cloud: the site service

It is a part of the worker, in one file: [sites.py](../demo/sites.py). The rest of the worker hardly knows that a site exists.

1. **Take the prefix off.** `d2c/GW-0001/fwd/FW-0101/register` becomes the registration of `FW-0101`, with a note that it came by `GW-0001`.
2. **Check it first.** The gateway must be a gateway, and the board must be of its site, in the cloud's own database. Anything else is dropped, with an alarm on the gateway. No new device is made from what a gateway says.
3. **Put the prefix on** for everything that is sent to a board, by the way that its newest registration came. One place does it, for answers, configuration, commands and firmware alike.
4. **Keep held and released itself.** The cloud's broker sees only the gateway. The worker drops the readings of a held board at once, whatever the gateway does.
5. **Make the list** from the database, whenever something in it has changed, and set it as the gateway's configuration. Many releases together make one new list.

**The order when a board is released:** first the list, then `stored`. The worker waits until the site's state names a list in which the board is released. Otherwise its first readings meet a broker that still refuses them.

**An old state doesn't count.** A board is released, held and released again within seconds. The list is then the first one again, and the last state names it, but the site may just be using the one in between. So after a list that took a board's release back, only a newer state counts for it.

**To hold or shut out:** the worker at once, then the list. A held board is also told `hold` right away, so that it stops by itself. Shutting out also bans the board at EMQX, in case it comes there directly.

**Holding the gateway holds its site.** The forwarder forwards nothing then, and the page says so before one does it.

**Holding the whole fleet** does that to every gateway. Its list then has no released board either, so the site's own broker takes no readings. Nothing from the cloud reaches the boards meanwhile, not even an update. To repair them, hold the boards themselves, and then lift the fleet's hold. A site without a connection doesn't hear of it: it goes on with its last list until it is back, and nothing from it reaches the cloud.

### 5.1 What a gateway may be blamed for

A gateway that speaks for a board of another site gets an alarm, and **isn't held without a person.** A healthy one can do it for a moment: when a board has just been moved to another site, its last messages are still on their way. That is why the demo's own rule for devices (A-18 in [architecture.md](architecture.md)) doesn't fit here.

**Nor is a board held for what only its gateway says.** A board that registers with another's serial number is refused, with an alarm. Directly, it would be held too, as its own certificate would prove who it was.

### 5.2 Who decides about the list

Only the cloud's database. An operator can't edit the list on the gateway's page, nor adopt one that was changed at the site: that would be a release without the releaser's right. It can only be sent again. A technician's approval comes in a later step (section 11).

### 5.3 The alarms

All are on the gateway:

| | |
|---|---|
| `not_its_device` | It spoke for a device that isn't of its site |
| `site_list` | The site uses another list than ours, a minute after it could have ours. Or the list is larger than the gateway takes |
| `no_site_state` | It is connected, and has said nothing of its site for 40 minutes |
| `denied_at_site` | The local broker refused messages of the site's devices, by a topic that they may not use. It says how many, and whose the last were. As it is the gateway's word, nobody is held for it |
| `readings_apart` | Readings in a batch don't count, and are kept apart. It says how many, whose and why (section 5.5) |
| `readings_lost` | The site's store says that readings won't come: it was full, they had expired or were too large, or it set them aside |
| `store_waits` | A reading has waited in the store for over two hours, or the store is 80 % full |
| `no_store` | The site's state has had no word of the store for a minute, though its readings should come from it |
| `store_is_a_copy` | Two readings came under one name, as from a copy of the store's disk |

`site_list`, `no_site_state`, `no_store` and `store_waits` are marked "Over" when the site does what we want again, and stay until somebody closes them. If the same
thing happens before that, the alarm is there again, with one more in its count.

### 5.4 What changes in the data

| | |
|---|---|
| `site` | New: its name |
| `device` | Which site it belongs to, and whether it is a gateway |
| `registration` | The gateway that it came by. Empty: directly |
| `site_state` | New: the last state of each gateway, and when |
| `device_time` | New: at which site each device was, and whether it was released, from when until when |
| `telemetry.reading` | New: `at`, the reading's own time. The chart goes by it |
| `telemetry.site_reading` | New: the name of each reading that came in a batch, and the whole of those that don't count |

One new operation moves a device to a site or away from it. It needs the releaser's right, and doesn't change the device's access. The API says of each device its site and the way it came. `GET /sites` has what each gateway said last, for the page **Sites**. **An installation from before must be made anew,** as it has neither the tables nor the gateways' CA.

### 5.5 Readings in batches

A gateway's store sends many readings in one message, and deletes them when the cloud has answered (the contract, section 4). The cloud's side is in one file: [site_readings.py](../demo/site_readings.py).

1. **Each reading has a name for ever:** its gateway, its store and its number there. One that we have already isn't counted again, however the store cuts its batches.
2. **The answer goes after the commit.** If anything fails before, there is no answer, and the store sends the batch again.
3. **A reading counts by what its device was at the reading's time,** not by what it is now. The table `device_time` remembers it. So one from before a hold or a move still counts when it comes an hour later. A gateway's clock may be up to a minute behind ours.
4. **The time is the gateway's word.** A reading without one, or with one over a minute ahead of ours, gets the time of its arrival. That time is kept beside it in any case.

**What doesn't count:**

| The reading | What happens |
|---|---|
| Has a topic that is never a store's, as a registration. Or is over 2 KB | Refused in the answer: `topic`, `too_large` |
| Has the name of another that we have | Refused: `conflict`, so that the store takes a new name. The first one stays as it is. The alarm is `store_is_a_copy` |
| Is of a device that was held then, or wasn't at this site, or can't be read | Kept apart, with the alarm `readings_apart`. The batch is confirmed |

**No alarm for what was on its way.** When a device is held or moved, its site hears of it a moment later. Readings from the minute after it are kept apart without an alarm, as no healthy device can avoid them.

**Why kept apart, and not refused:** the contract has no reason for these in its answer. Without one, a single faulty device could stop its whole site, as the same batch would come again and again. Nobody can make such a reading count later. A person can look at it in the database: the newest 1,000 of each gateway are kept whole, and of older ones only the topic and the time.

**What to know of it:**

- **The names are deleted with the readings,** after 7 days. A copy that comes later, as from a gateway that was on a shelf, is taken as new. No reading is then there twice, as the first one is gone. But whoever adds readings up for longer must keep the names as long, or the ranges of their numbers (the contract, section 4.5).
- **A gateway that catches up after a long outage can raise `traffic_rate`** on itself or on a device, if it takes over 10 minutes. Nobody is held for it.
- **A full batch of 200 readings took 94 ms** from the gateway and back, in the middle of 160 (2027-01-02, on a laptop). That is 2,100 readings a second, from one gateway that waits for each answer.

### 5.6 From one by one to the store, and back

**It begins by itself,** in steps that each wait for the gateway's word, so no reading is lost:

1. The gateway begins with a rule for each reading, one by one.
2. The site's state says that it has a store. The cloud sends the domain `readings`.
3. The state says that the store uses it. Only then does the cloud take the two rules for readings away from the forwarder.

**An operator can go back,** with a button on the page **Sites** or `PUT /sites/{name}/readings`. First the forwarder gets its two rules again, and then the store gets settings without the site's devices. What it still has comes in batches all the same. That is for a store that is faulty. The cloud never goes back by itself.

**A few readings count twice** in both directions: those from the seconds in which both take them. **Rules that an operator has changed by hand stay,** and the cloud then doesn't switch by itself.

### 5.7 Live: within a second, while somebody is looking

An operator presses **Live for 15 minutes** on the page **Sites**, or beside the chart of a site's device. Or `PUT /sites/{name}/live`, for up to an hour.

1. **The cloud sends the gateway a time** (`live_until`) in the domain `readings`. Until then, the store lets a reading wait for a quarter of a second only.
2. **It ends by itself, at the site.** Nobody has to remember it, and nothing is sent for it, so it also ends while the link is cut. A gateway whose clock isn't set can't tell the time, and stays live until it is set.
3. **The page says** *Live as soon as the site knows*, and then *Live*, when the site's state names these settings.

**It makes the way fast, not the devices.** A device that measures every 5 seconds still does.

**Each press is a change of the gateway's configuration,** and counts against its limit: 15 at once, and then one each 10 minutes. So nobody can wear out the gateway's storage with it. A press can also take half a minute to count, if the gateway has just confirmed many other changes.

**Why a button, and not by itself when a page is open:** each page that is opened or closed would change the gateway's configuration, and a page that somebody forgot would cost messages for days.

**It can't be had** while the readings come one by one, as each comes at once then, nor with settings that somebody wrote by hand: those stay as they are.

## 6. What the cloud can't see

- **At once, which boards are connected.** A board counts as connected while its gateway is. The page **Sites** names those that haven't been there for five minutes. A command to a board that is unplugged isn't answered, and expires.
- **What a refused message was.** A board that tries another's topic is stopped at the site. The cloud is told how many and whose, and raises an alarm. Its automatic hold needs more than a gateway's word, so it doesn't work for boards at a site.
- **Two boards with one identity, as such.** Directly, the cloud's broker says that one pushes the other out, which is the alarm `clone`. At a site, the cloud sees only what follows: the one that was pushed out comes back after 5 to 10 minutes and registers again, and so on without end. The demo keeps each registration, and raises no alarm for it.

[duties.md](duties.md) says it too.

## 7. What the contract got from this

It is a draft, and the reference is there to find such things. The client's release 0.10.0 has them all, and the demo uses them since 2027-01-02:

| Found | In the contract now |
|---|---|
| The architecture (9.4) says that the site reports devices that are on the list and never came. There was no field for them | `away` |
| Refused messages of a listed device weren't reported | `denied` |
| "Refused, and its connection ended" isn't what Mosquitto 2.0 can do for a device that isn't on the list | It can say nothing and hear nothing. Its connection ends when it is taken off |
| Nothing said how soon an approved device registers. If its subscription was refused, the client waits ten minutes | Grant its subscriptions, and deliver nothing. Then it takes five minutes at most |
| A state that is sent when nobody listens is lost, as just after a restart of the local broker | Send it again until somebody has taken it. Mosquitto says so: reason code 16, no matching subscribers |

## 8. What was tried

Before it was built, and the two about subscriptions and the cut link while building it. On 2026-12-30, Mosquitto 2.0.21 with its dynamic security plugin, and Python programs with certificates in place of the boards:

| Tried | Result |
|---|---|
| A device that isn't listed | It connects. Its subscription and its messages are refused, and its name is in the broker's messages |
| It is put on the list, limited | Its registration passes, its readings are refused |
| Released, by more rights for its role | They count at once, and its connection goes on |
| Its role is taken away, or it is taken off the list | Its connection ends at once. The others' go on |
| One role for all, with the device's name filled in by the broker | Doesn't work in this version. So each device needs a role of its own |
| A subscription of a device that isn't listed, refused | The client doesn't register for ten minutes, also after it is put on the list, and on a new connection too |
| The same, granted by a second, empty set of rules beside the plugin's | It hears nothing. Once it is on the list, its next registration passes |
| With it all built: the gateway's link cut for 75 seconds, while a board sends a reading each second | None of 106 was lost. The 74 from the cut came within a second after it, with that time |
| The same with the store (2027-01-02): the link cut for about a minute, and the store started again meanwhile. 20 numbered readings a second, and 10,000 more | None of 880 and of 10,000 was missing or there twice, each with its own time. All came within 2 seconds. A new device's registration took 0.1 s |
| Live (2027-01-02), 20 numbered readings a second, from the device to the cloud's database | Half of them within 0.21 s, and all within 0.37 s |
| The same just after a cut, with 10,000 readings waiting | The same: 0.21 s and 0.39 s. The backlog took 10 s, as it leaves room for them. Without that it took 2 s |
| A link of 150 kbit/s, calculated and not real, with a backlog of 3,600 readings and a new one each second | No new one took 2 seconds, and the backlog came within the same minute |
| The same with 5,000 readings in a fifth of a second, and room for 1,000 in the local broker's queue | The broker dropped 2,854, after it had acknowledged them. So the queue is 10,000 now |
| Two boards with one identity, the second a copy of `FW-0102` with its storage. The client's wait after it is pushed out was set to its least, 30 to 60 seconds, and is 5 to 10 minutes otherwise (2026-12-31) | They took turns. The cloud had four registrations within three minutes, each with a new request ID |
| A socket in a volume, between two containers without a common network, each with its own user | Works, if whoever makes the socket lets others write to it. So the passwords at the local broker count, as they should |
| The broker as Debian installs it, in a container on Ubuntu | It can't read its settings: the computer's own AppArmor rules for Mosquitto hold in the container too. A copy under another name works, as in the client's tests |

The client's documents have more: unchanged firmware through a gateway, updates too, and a gateway's certificate as the broker's.

## 9. The tests

Each with the real firmware, `iotc-ref` and both brokers, if nothing else is said.

| # | What | How |
|---|---|---|
| 1 | A board registers, is configured, commanded and updated through the site | [test_site.py](../tests/system/test_site.py): `a_board_does_everything_through_its_site`. The way is `GW-0001` each time |
| 4 | A held board is held at the site too. One that isn't on the list is refused | `test_site.py`: `the_site_itself_holds_a_device`, `one_that_isnt_on_the_list_is_mute_and_the_cloud_is_told`: the local broker's own answers, to a certificate of the manufacturer's |
| 5 | A gateway that speaks for another site's device is refused, with an alarm | [test_sites.py](../tests/system/test_sites.py): a gateway of a second site, made by the test. The device's data doesn't change |
| 6 | The boards refuse a genuine gateway that isn't theirs | [other_gateway.py](../tests/system/other_gateway.py), at the site's address: with another gateway's name, or a certificate of the manufacturer's CA, no board says a word of MQTT. With the right one they do |
| 2 | The link is cut for over 40 seconds, and the store is started again meanwhile. No reading is missing and none counts twice | [store_cut.py](../tests/system/store_cut.py): each reading has a number, and the time that it had at the site |
| 3 | A new device registers while 10,000 readings come in | `store_cut.py`: within two seconds after the link is back |
| + | While the site is live, a reading is in the cloud's database within 1.5 seconds. Beside a backlog, within 2 | `store_cut.py` |
| + | The boards can't reach the cloud directly | `no_way_out` in [test.sh](../test.sh), from their container: no way to any part of the cloud |
| + | The site goes on with its last list | [site_alone.py](../tests/system/site_alone.py): the gateway is stopped and its storage deleted, and the local broker restarted. The site still holds one device, and lets another speak |
| + | `stored` never comes before the list | `site_alone.py`: the site program is stopped, and a board released. It stays held until the program is back |
| + | A device reaches nothing but its own topics at the site | `test_site.py`: `a_device_reaches_nothing_but_its_own` |
| + | The cloud is told who isn't there, and of a refused message | `test_site.py`: `the_cloud_is_told_who_isnt_there`, `the_cloud_is_told_of_a_message_that_the_site_refused`. How the log is read: [test_site_broker.py](../tests/unit/test_site_broker.py) |

**The store alone** is in [test_site_store.py](../tests/unit/test_site_store.py): a full disk, a damaged file, a power cut, a copy, a cloud that never answers, and a slow link with a backlog. The cloud's side of it, with a store in the test: [test_site_readings.py](../tests/system/test_site_readings.py), and the switch in [test_site_switch.py](../tests/system/test_site_switch.py).

**With a gateway in Python,** `test_sites.py` also has `stored` and the list, the way of commands and orders, a held board, one that is shut out, a held gateway, a move, a batch, and what no gateway should send. Tests 1 and 4 repeat the main ones with the real programs.

## 10. Built in parts

| | What | Why apart |
|---|---|---|
| **A** | The cloud's side: the data, the site service, the operation, test 5, with a gateway in Python | It can be read and tested without a new container, and everything about access is in it |
| **B** | The site: the three programs, the boards, the page, the other tests | It changes nothing in who may do what |
| **C** | The cloud takes batches, with a store in Python | It could be tested before there was a store |
| **D** | The store, and the switch to it | The old way ends only when the new one works |
| **E** | New readings first, and live | No reading may be lost before one is made fast |

## 11. Not in it

A second gateway, a technician's approval, signed commands, limits for each device, a TPM and hardening. The architecture has all of them. It also can't show a mobile network or a gateway's real load.

## 12. What was decided

By the owner, on 2026-12-30:

| # | Question | Decided |
|---|---|---|
| 1 | Readings one by one until the store is there? | Yes. The site is useful to look at from the first day, and the rule goes away with the store |
| 2 | Three containers, and not one? | Yes. Each program then has its own user and secrets, and no container needs more rights to start the others |
| 3 | Moving a device to a site from the page, in this step? | Yes. Without it, `FW-0103` can only be refused, and never approved |
| 4 | The contract's gaps now, or once before the store? | Once, before the store. Done in the client's release 0.10.0 |
