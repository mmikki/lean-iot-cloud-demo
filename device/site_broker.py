"""Runs the site's broker, and reads its log for the site's program (docs/site.md, section 4): who comes and goes, and whose
messages it refuses. Mosquitto names a refused message only in its log for finding faults, which is long and names every message.
So only this part reads it, and leaves in a file what it adds up to. FOR DEMONSTRATION ONLY."""

from __future__ import annotations

import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

REPORT = Path("/run/site/seen.json")
MOST = 1000             # devices that are remembered, besides those that are connected
CAME = re.compile(r"\d+: New client connected from \S+ as (\S+) \(.*, u'(\S+)'\)\.")
WENT = re.compile(r"\d+: (?:Client|Bad socket read/write on client) (\S+?):? (?!already connected)\S.*")
DENIED = re.compile(r"\d+: Denied PUBLISH from (\S+) \(.*")
# What it writes only to find faults. The rest is for the container's log, as before.
DEBUG = re.compile(r"\d+: (?:Denied |Sending |Received |No will |Will message |\t).*")


class Report:
    """`came`: when each came last, and when it went, if it did. `denied`: how many of its messages were refused, and when the
    last was. The newest are last. Names are as the broker has them, so the program's own and the forwarder's too."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.came: dict[str, list] = {}
        self.denied: dict[str, list] = {}

    def line(self, line: str) -> bool:
        """Whether it says something new. The broker takes both of a device's names from its certificate."""
        if m := DENIED.fullmatch(line):
            self.denied[m[1]] = [self.denied.pop(m[1], [0])[0] + 1, self.clock()]
            if len(self.denied) > MOST:
                del self.denied[next(iter(self.denied))]
        elif m := CAME.fullmatch(line):
            if m[1] != m[2]:
                return False
            self.came.pop(m[1], None)
            self.came[m[1]] = [self.clock(), None]
            for name in [n for n, (_, went) in self.came.items() if went is not None][:-MOST]:
                del self.came[name]
        elif (m := WENT.fullmatch(line)) and self.came.get(m[1], [0, 0])[1] is None:
            self.came[m[1]][1] = self.clock()
        else:
            return False
        return True

    def write(self, file: Path) -> None:
        new = file.with_suffix(".new")
        new.write_text(json.dumps({"came": self.came, "denied": self.denied}))
        new.replace(file)


def main() -> int:
    os.umask(0o022)
    report = Report()
    report.write(REPORT)        # before the broker lets anybody in: what an earlier one left doesn't count
    # Its socket is for programs of other users, and the password decides.
    broker = subprocess.Popen(["site-broker", "-c", "/etc/site.conf"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, umask=0)
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: broker.terminate())
    fd, rest, new, due = broker.stdout.fileno(), b"", False, 0.0
    while True:
        if select.select([fd], [], [], 0.2)[0]:
            if not (got := os.read(fd, 65536)):
                return broker.wait()
            *lines, rest = (rest + got).split(b"\n")
            for line in (x.decode("utf-8", "replace") for x in lines):
                new |= report.line(line)
                if not DEBUG.fullmatch(line):
                    print(line, flush=True)
        if new and time.monotonic() >= due:     # not for each message of a device that sends without end
            report.write(REPORT)
            new, due = False, time.monotonic() + 0.5


if __name__ == "__main__":
    sys.exit(main())
