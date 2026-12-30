# A site behind one gateway: the design

**Status:** agreed on 2026-12-30. **The cloud's side is built** (part A of section 10), and tested with a gateway in Python. The site itself, with its three programs and its boards, isn't there yet. Section 8 says what was tried before.

**For** whoever reads or builds this part of the demo. It carries out two documents of the client, which say why a site has a gateway and what it must do:
[site-gateway.md](https://github.com/mmikki/lean-c-iot-client/blob/v0.9.0/docs/site-gateway.md), the architecture, and
[site-contract.md](https://github.com/mmikki/lean-c-iot-client/blob/v0.9.0/docs/site-contract.md), what the gateway and the cloud send each other. They are called *the architecture* and *the contract* here.

## 1. What it shows

A small site: one Linux gateway, and emulated boards that reach the cloud only through it. The boards run the same signed firmware as the others.

**In this step the readings pass one by one,** as the other messages do. The store that keeps them through an outage, and sends them in batches, is the next step. Until then a cut link loses readings, and the page says so.

| Who | What it is |
|---|---|
| `site-1` | The site. Only an entry in the cloud's database |
| `GW-0001` | Its gateway, with the client's `iotc-ref` and its forwarder |
| `FW-0101`, `FW-0102` | Boards that belong to the site |
| `FW-0103` | A genuine board that somebody plugged in at the site. The cloud hasn't approved it |

A walk through it: release `GW-0001`, then `FW-0101`. Its readings appear, marked *by GW-0001*. `FW-0103` waits at the door. Add it to the site, and it registers.

## 2. The parts

```mermaid
flowchart LR
    subgraph S["The site's network: no way out"]
        B["Site boards<br/>FW-0101 to FW-0103"] -->|mutual TLS| M["Local broker<br/>Mosquitto"]
        P["Site program"]
    end
    subgraph C["The cloud's network"]
        G["Gateway<br/>iotc-ref, forwarder"] -->|one mutual TLS connection| E["EMQX"]
        E <--> W["Worker<br/>with the site service"]
    end
    M <-->|"a socket in a file"| G
    P <-->|"the same"| M
    G -->|"site.cbor"| P
```

Three new programs, each in a container of its own with its own user and secrets, as the demo's other parts. On a real gateway they would be three services on one computer.

| Part | Does | Can't |
|---|---|---|
| **Local broker** | Meets each board with mutual TLS, and lets it use its own topics only | Reach the cloud |
| **Gateway** | Carries topics between the local broker and the cloud. Writes the site's list to a file (`--site-dir`) | Be reached from the site's network, or change the local broker's rules |
| **Site program** | Makes the local broker's rules from the list. Reports the site's state | Read or send a board's messages |

**The boards have no way to the cloud but this one.** The gateway's part and the local broker share no network, only a socket in a volume. So nothing is routed, and a test can show it.

## 3. Identities

| | |
|---|---|
| **A CA for gateways only** | The boards at the site trust this one, and not the manufacturer's. Otherwise a sensor's certificate could pass for a gateway's |
| **The gateway's certificate is used twice:** to the cloud, and as the local broker's | It has the DNS name `gw-0001.gw.demo.internal`, and may be used as a client and as a server |
| **Each board expects that name** | A setting of the board (`TAG_SERVER_NAME`, new in the client's release 0.9.0). Another genuine gateway is refused |
| **EMQX trusts the gateways' CA too,** on the devices' listener | A gateway is a device like any other there: limited until a releaser releases it |

**A shortcut that must be said:** the gateway's key is in a software token for `iotc-ref`, and in a file for Mosquitto. On a real gateway it is in the TPM only.

## 4. At the site

**The rules come from the list and nothing else.** The local broker starts without any, so it lets nobody do anything. The site program reads `site.cbor`, and gives each board on it a role of its own:

| The list says | The local broker | Its connection |
|---|---|---|
| `{}` | Registration, configuration, health and firmware only | Ended once, so that it registers again: a board that is new here, and one that had more before and must now hear `hold` |
| `released` | All its own topics | Goes on |
| Not there | Nothing: it can say nothing and hear nothing | Ended when it is taken off the list |

- **Mosquitto's own plugin does it,** *dynamic security*, by messages from the site program. No restart, and only the board concerned loses its connection.
- **A board that isn't on the list can still connect,** as Mosquitto accepts the certificate before the plugin is asked. It is mute and deaf then. The contract says "refused", and should say this instead (section 7).
- **The last list outlives everything:** the gateway's storage, the site program and the broker. After any restart the site program gives the broker the rules again.
- **Who is at the door** comes from the broker's own messages about connections.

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

### 5.4 What changes in the data

| | |
|---|---|
| `site` | New: its name |
| `device` | Which site it belongs to, and whether it is a gateway |
| `registration` | The gateway that it came by. Empty: directly |
| `site_state` | New: the last state of each gateway, and when |

One new operation moves a device to a site or away from it. It needs the releaser's right, and doesn't change the device's access. The API says of each device its site and the way it came. The page **Sites** comes with part B. **An installation from before must be made anew,** as it has neither the tables nor the gateways' CA.

## 6. What the cloud can't see

- **Which boards are connected.** The site's state has only their number. So a board counts as connected while its gateway is, and the page shows when it was last heard. A command to a board that is unplugged isn't answered, and expires.
- **What the local broker refuses.** A board that tries another's topic is stopped at the site. The cloud isn't told, so its automatic hold doesn't work for boards at a site.
- **Two boards with one identity.** Directly, the cloud's broker sees that one pushes the other out, which is the alarm `clone`. At a site, only the local broker sees it.

[duties.md](duties.md) says it too, and the page will.

## 7. What this asks of the contract

It is a draft, and the reference is there to find such things. **Proposed: collect them, and change the contract once,** in the client's repository before the store is built, as that step needs a new release anyway.

| Found | Proposed |
|---|---|
| The architecture (9.4) says that the site reports devices that are on the list and never came. The contract has no field for them | `away`: at most 32 serial numbers, with since when, as `refused` has |
| Refused messages of a listed device aren't reported | A count, and the last few serial numbers |
| "Refused, and its connection ended" isn't what Mosquitto 2.0 can do for a device that isn't on the list | "It can say nothing and hear nothing. Its connection is ended when it is taken off" |

## 8. What was tried

On 2026-12-30, Mosquitto 2.0.21 with its dynamic security plugin, and Python programs with certificates in place of the boards:

| Tried | Result |
|---|---|
| A device that isn't listed | It connects. Its subscription and its messages are refused, and its name is in the broker's messages |
| It is put on the list, limited | Its registration passes, its readings are refused |
| Released, by more rights for its role | They count at once, and its connection goes on |
| Its role is taken away, or it is taken off the list | Its connection ends at once. The others' go on |
| One role for all, with the device's name filled in by the broker | Doesn't work in this version. So each device needs a role of its own |
| A socket in a volume, between two containers without a common network, each with its own user | Works, if whoever makes the socket lets others write to it. So the passwords at the local broker count, as they should |
| The broker as Debian installs it, in a container on Ubuntu | It can't read its settings: the computer's own AppArmor rules for Mosquitto hold in the container too. A copy under another name works, as in the client's tests |

The client's documents have more: unchanged firmware through a gateway, updates too, and a gateway's certificate as the broker's.

## 9. The tests

Each with the real firmware, `iotc-ref` and both brokers, if nothing else is said.

| # | What | How |
|---|---|---|
| 1 | A board registers, is configured, commanded and updated through the site | As the other boards' tests, and the way must be `GW-0001` each time |
| 4 | A held board is held at the site too. One that isn't on the list is refused | The local broker's own answers, with a board's certificate. And with a worker that has stopped, so that only the site can be the one that refuses |
| 5 | A gateway that speaks for another site's device is refused, with an alarm | **Done,** in [test_sites.py](../tests/system/test_sites.py): a gateway of a second site, made by the test. The device's data doesn't change |
| 6 | The boards refuse a genuine gateway that isn't theirs | Another gateway's certificate at the site's address: no board says a word of MQTT. With the right one they do |
| + | The boards can't reach the cloud directly | From their container: no way to EMQX |
| + | The site goes on with its last list | The gateway's storage deleted, and the local broker restarted |
| + | `stored` never comes before the list | The site program stopped, a board released: it must stay held |

Numbers 2 and 3 of the architecture's section 13 are the store's.

**With a gateway in Python,** `test_sites.py` also has `stored` and the list, the way of commands and orders, a held board, one that is shut out, a held gateway, a move, a batch, and what no gateway should send. Tests 1 and 4 repeat the main ones with the real programs.

## 10. Built in two parts

| | What | Why apart |
|---|---|---|
| **A,** built | The cloud's side: the data, the site service, the operation, test 5, with a gateway in Python | It can be read and tested without a new container, and everything about access is in it |
| **B** | The site: the three programs, the boards, the page, the other tests | It changes nothing in who may do what |

## 11. Not in it

The store, a second gateway, a technician's approval, signed commands, limits for each device, a TPM and hardening. The architecture has all of them. It also can't show a mobile network or a gateway's real load.

## 12. What was decided

By the owner, on 2026-12-30:

| # | Question | Decided |
|---|---|---|
| 1 | Readings one by one until the store is there? | Yes. The site is useful to look at from the first day, and the rule goes away with the store |
| 2 | Three containers, and not one? | Yes. Each program then has its own user and secrets, and no container needs more rights to start the others |
| 3 | Moving a device to a site from the page, in this step? | Yes. Without it, `FW-0103` can only be refused, and never approved |
| 4 | The contract's gaps now, or once before the store? | Once, before the store |
