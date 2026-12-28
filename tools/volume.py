#!/usr/bin/env python3
"""How much a fleet sends and stores: volumes, not prices. Prices change,
and depend on your contract; put these numbers into your provider's own
calculator. docs/production.md, section 5.

    tools/volume.py --devices 10000 --interval 60
"""

import argparse

DAY, MONTH, YEAR = 86400, 30 * 86400, 365 * 86400


def volumes(devices: int, interval_s: float, payload: int, topic: int, readings: int, commands_day: float,
            reconnects_day: float, keepalive_s: int, retention_days: float, row: int, health_s: float,
            report: int) -> dict[str, float]:
    telemetry = devices / interval_s
    # A connection: registration, its answer, the full report, its answer.
    connection = 4 * devices * reconnects_day / DAY
    commands = 2 * devices * commands_day / DAY
    health = devices / health_s if health_s else 0
    messages = telemetry + connection + commands + health
    return {
        "Connections at once": devices,
        "Messages a second, average": messages,
        "Messages a month": messages * MONTH,
        "Keep-alive pings a month": devices / keepalive_s * MONTH if interval_s > keepalive_s else 0,
        "Telemetry received a month, GB": telemetry * MONTH * (payload + topic + 5) / 1e9,
        "Readings (rows) a month": telemetry * readings * MONTH,
        f"Stored after {retention_days:g} days, as this demo does, GB":
            telemetry * readings * min(retention_days * DAY, 100 * YEAR) * row / 1e9,
        "Health reports a month": health * MONTH,
        f"Health reports stored, the newest {KEPT:,} of each device, GB": devices * KEPT * report / 1e9 if health_s else 0,
        "Connections a second if all return within 5 minutes": devices / 300,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--devices", type=int, required=True)
    p.add_argument("--interval", type=float, required=True, help="seconds between a device's telemetry messages")
    p.add_argument("--payload", type=int, default=50, help="bytes of a message (the demo's: about 50)")
    p.add_argument("--topic", type=int, default=30, help="bytes of its topic")
    p.add_argument("--readings", type=int, default=3, help="readings in a message")
    p.add_argument("--commands", type=float, default=1, help="commands a day to each device")
    p.add_argument("--reconnects", type=float, default=2, help="connections a day of each device")
    p.add_argument("--keepalive", type=int, default=300, help="seconds (the client's reference applications')")
    p.add_argument("--retention", type=float, default=7, help="days")
    p.add_argument("--row", type=int, default=ROW,
                   help="bytes stored for each reading, with its indexes, once (measured: docs/limits.md)")
    p.add_argument("--health", type=float, default=3600, help="seconds between a device's health reports; 0: none")
    p.add_argument("--report", type=int, default=REPORT,
                   help="bytes stored for each report (measured: 658, and 1,439 with a modem)")
    a = p.parse_args()
    for name, value in volumes(a.devices, a.interval, a.payload, a.topic, a.readings, a.commands, a.reconnects,
                               a.keepalive, a.retention, a.row, a.health, a.report).items():
        print(f"{name:62} {value:>18,.{1 if value < 100 else 0}f}")
    print("\nVolumes only: no copies, backups, retries or service minimums. Not a quote, and not a design.")


ROW = 130
REPORT = 658
KEPT = 1000         # demo/health.py: KEEP_REPORTS

if __name__ == "__main__":
    main()
