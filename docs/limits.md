# What the demo takes, measured

Measured on 2026-12-24 with `tools/measure.sh`, on one laptop (Intel Core
i5-1135G7, 8 threads, 45 GB of memory), with everything on it: the broker, the database, the
worker, and the ten Python devices that sent the messages. Each message had
three readings, and each rate ran for 5 seconds, once.

| Messages a second | Sent | Stored | The last one stored after |
|---|---|---|---|
| 50 | 250 | 250 | 0.1 s |
| 100 | 500 | 500 | 0.1 s |
| 200 | 1,000 | 1,000 | 0.1 s |
| 400 | 2,000 | 2,000 | 0.1 s |
| 800 | 4,000 | 4,000 | 0.1 s |
| 1,600 | 8,000 | 8,000 | 1.8 s |

- **The worker keeps up with 800 messages a second.** At 1,600 it fell
  behind: 8,000 messages took it about 6.8 seconds, some 1,200 a second. Had
  it gone on, messages would have been lost, as telemetry is sent at QoS 0.
- **A reading takes 130 bytes of storage** with its indexes. So a message
  with three readings, some 50 bytes when sent, takes 390.
- **A health report takes 658 bytes, and 1,439 with a modem,** with its index:
  measured on 2026-12-28 with 50,000 of each. So a device's newest 1,000 take 0.7 to 1.4 MB.

**Don't size a product from this.** It says nothing about many connections,
long runs, a full disk, or everyone reconnecting at once, and ten devices
are not ten thousand. It only shows how far a demo is from a platform:
800 messages a second is 48,000 devices that send once a minute, all through
one process, with nothing to take over when it stops.
