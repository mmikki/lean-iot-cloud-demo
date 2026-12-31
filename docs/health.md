# The health report

Status: **agreed by the owner on 2026-12-28** (section 9).

> **For demonstration only,** as everything here: [production.md](production.md).

## 1. What it shows

A device can look healthy and do nothing: the client keeps the connection
alive while the application behind it is dead. Since release 0.7.0 the
client can tell the cloud how the device is, every hour and when a problem
begins or ends. This is the cloud's side of it.

Three things are easy to see:

1. A device that is connected but doesn't do its work.
2. A modem with a strong signal and a bad connection, and which layer failed.
3. A held device that still tells how it is. It is often the one in trouble.

What a report contains, and why, is in the client's
[health-report.md](https://github.com/mmikki/lean-c-iot-client/blob/v0.11.0/docs/health-report.md).
What the cloud should do with it is in its
[cloud guide](https://github.com/mmikki/lean-c-iot-client/blob/v0.11.0/docs/cloud-guide.md),
section 5. lean-iot-gateway's
[page about it](https://github.com/mmikki/lean-iot-gateway/blob/main/docs/health.md)
has the costs and the reasons.

## 2. The way of a report

```mermaid
flowchart LR
    D["Device"] -->|"d2c/SERIAL/health"| E["EMQX"] --> W["Worker"]
    W -->|"each report"| R[("telemetry.<br/>health_report")]
    W -->|"what is wrong"| A[("platform.<br/>alarm")]
    R --> P["Web part"]
    A --> P
    O["Operator"] -->|"interval, in the<br/>domain health"| P
```

1. **The worker checks the report, stores it, and sends no answer.** It takes
   those of held devices too, and none from a device that is shut out.
2. **It compares the report with the one before,** and raises or updates alarms.
3. **The page shows the newest,** and what changed since the one before.

**One weakness, which the documents must state:** the device believes that its
report arrived when EMQX acknowledges it, before the worker has stored it. If
the worker is away for longer than its session at the broker, an hour, reports
are lost. The next one makes up for the counters, but not for the peaks.
lean-iot-gateway stores first and acknowledges then.

## 3. Checking a report

What a device sends is untrusted, as everywhere here: at most 2,048 bytes, JSON,
and checked against the client's schema.

**But the schema alone is too strict.** The cloud guide says not to refuse a
report for a field one doesn't know, as a newer device may send more. The schema
describes what this release sends, and allows nothing else. Tried on 2026-12-28 with the
example from the schema:

| The report has | Schema alone | Here |
|---|---|---|
| A field that a later release added | Refused | **Taken** |
| A new reason for a lost connection | Refused | **Taken** |
| Text for a number, a negative count, a missing part, HTML in a problem's name | Refused | Refused |
| A new kind of connection, or another format version | Refused | Refused: we wouldn't know what it means |

So an unknown name is stored and not shown, and a known one must be right. A
refused report raises the alarm `invalid_message`, as today.

## 4. What raises an alarm

Few things, as the cloud guide advises: the rest is shown, and nobody is called.

| Alarm | When |
|---|---|
| `not_working` | The work expected rose by 3 or more since the report before, and the work done didn't rise at all |
| `problem` | The report names a problem that goes on. The detail lists their names |
| `no_health` | The device is connected, and has sent no report for two intervals and 300 s |

- **After a restart the counters begin at 0** (`uptime_s` got smaller), so the
  report is then compared with 0 and not with the one before. So is one whose counters went back, or whose
  `uptime_s` grew by less than the time between the two reports.
- **A problem that is over** (`ended_s`) raises no alarm. The page shows it.
- **One alarm for all problems of a device,** not one for each name: a hostile
  device could otherwise make up names without end.
- **A person closes an alarm,** as all others here. When the device says that the trouble is over, the alarm's detail says so.
- **`no_health` only for a device that has the module:** its configuration has
  the domain `health`, or it has sent a report before. The interval is the longer one
  of the last report's and the configuration's. Otherwise a change from 5 minutes to
  an hour would raise a false alarm.
- **No report changes a device's access.** It may be wrong, or a lie.

## 5. The devices

| Device | What it reports |
|---|---|
| `DEMO-…`, Linux | The client's counters, its work, and a failing sensor. With a fault `modem`: the connection and the modem too |
| `FW-…`, emulated boards | The same, and its Ethernet connection and least free memory |
| `MODEL-0001` | Nothing: it stays a model of the configuration only. It shows how a device without the module looks |

A device's work is its telemetry: each message due is expected, and done if every sensor was
read. **A held device's telemetry is off,** so its report has no work in it, and the page says why.

**A visitor shouldn't wait an hour.** The client sends the first report within a
minute of the registration's answer, and then at most one every 5 minutes. So
faults are made by a command that starts the device anew with the fault:

```
./demo.sh break DEMO-0002 sensor    its temperature sensor fails from now on
./demo.sh break DEMO-0002 modem     it has a modem, with a strong signal and much noise
./demo.sh break DEMO-0002 flood     it publishes more than its own limit allows
./demo.sh repair DEMO-0002
```

| Fault | What the page then shows |
|---|---|
| `sensor`, on a released device | Usually within a minute: **connected, and not working.** Two alarms, `not_working` and `problem` |
| `modem` | -84 dBm and yet a bad connection, data connections that the operator ended, and the last loss with its layer |
| `flood`, on a released device | The problem `publish_limit`, and the alarm `problem`. It stays connected, and the messages over the limit are never sent |

**Sometimes the first report comes too soon** to show it all, as the client picks a
random moment within that minute. Then the next one does, after an interval, or one runs the
command again: the device starts anew each time. So the walk-through sets the interval to 5 minutes first.

**The flood is a small one.** Since release 0.8.0 the client limits what its application
publishes, by default to 10 messages and 32 KB a second. The reference application can't
publish that much. So the fault makes the limit tiny instead, and the usual telemetry is over it.

**The modem is simulated,** with the client's own test program, and the page says
so. It shows what a report looks like. It proves nothing about real modems.

## 6. The page

- **The list of devices** gets a column, Health: *Well*, *Not working*, *Problems*, *Silent*, or *Tells nothing*. Of a device that is away, it is what it said last. *Well* and not *working*: a held device has no work to tell of.
- **A device's page** gets a part, Health:
  - when the last report came, and when the next is due
  - the work done and expected since the report before
  - its problems, how long each has lasted, and those that are over. Of `config_waits` it says what it means, here and beside the
    change that waits: too many changes came, and somebody must find out who sends them. They don't come by our worker, whose
    own limit is lower ([data-model.md](data-model.md#how-much-may-be-sent-down))
  - why connections ended, and how long answers took
  - with a modem: strength **and** noise beside each other, each with a word such as *strong* or *noisy*, and the last loss. The words' limits are rules of thumb for 4G: strong from -90 dBm, weak below -105 dBm, clean from 10 dB, noisy below 0 dB
  - the whole report as the device sent it, folded away, and the last 20 with their times
- **What the device didn't tell is shown as "not told",** never as 0.
- **The interval** is changed under Configuration, as every domain:
  `{"interval_s": 300}` in `health`.

The API gets `GET /devices/{serial}/health-reports`, and each device in the list its
health in one word. (`/health` is there already, and is the demo's own.)

## 7. How long it is kept, and what it costs

**The newest 1,000 of each device:** six weeks of hourly reports, or three and a half days
at one every 5 minutes. A number and not a time, because a held device may send
reports too, and a hostile one as many as it likes.

The two examples in the schema have 438 bytes, and 1,008 with a modem. For
10,000 devices that report hourly, that is 240,000 messages and 0.1 to 0.24 GB a
day, before indexes. `tools/volume.py` counts them.

They are in the schema `telemetry`, apart from the platform's own data. So they can
move to an analytics platform together with the readings.

## 8. What the demo leaves out

| Left out | What a product does |
|---|---|
| Comparing devices with each other | By kind of connection, operator and software version. A fault of a whole release shows only there |
| Thresholds for signal, delays and segments sent again | First learns from its own fleet what is normal |
| A limit on how often a device may report | Does it at the broker. lean-iot-gateway has one |
| Monitoring with rights to the reports alone | An account that sees no other data of the devices |
| Telling somebody | The alarms are only on the page here |

## 9. The owner's answers (2026-12-28)

Yes to all five, as proposed.

| # | Question | Proposed, and agreed |
|---|---|---|
| 1 | Faults made by a command, with all devices healthy at the start? | **Yes.** One sees a healthy device become ill, and well again. A device that is always broken would look like a fault of the demo |
| 2 | Only the three alarms of section 4, closed by a person? | **Yes.** Closing them by itself would be more comfortable, but then a fault that comes and goes disappears before anyone has seen it |
| 3 | Take reports with fields we don't know? | **Yes,** as the cloud guide says. It is the one place where the demo is less strict than the schema |
| 4 | A simulated modem? | **Yes,** clearly marked. The connection is the most common trouble in the field, and without it the most useful part of the report isn't seen |
| 5 | Hourly by default, as in the client? | **Yes.** The demo shows the real setting, and changing it is a good example of configuration |

## 10. Steps

| Step | What can be shown |
|---|---|
| **a** | The devices send reports, and the worker checks and stores them. The API gives them out |
| **b** | The three alarms, and the page |
| **c** | `break` and `repair`, the simulated modem, the walk-through in the README, and the other documents |

**The tests,** with the real client: a held device's report, a changed
interval, and each fault. With a device simulated by the test: a restart between two reports, each alarm and
its limits, a newer device's fields, hostile content, a flood, another device's topic, and the
worker stopped halfway.

**An existing installation must be reset,** for the new table.
