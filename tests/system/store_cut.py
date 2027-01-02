"""The site's store with all the real programs while the link to the cloud is cut (docs/site.md, section 9, tests 2 and 3).
test.sh cuts it, and runs these between. The device is in Python, so that we know what it sent."""

import itertools
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from at_site import GATEWAY, LISTED_S, TAKEN, AtSite, gateway_is_released, on_the_list, the_site
from conftest import until

SENDER, NEW, KEPT = "T-CUT-1", "T-CUT-2", Path("/state/cut.json")
CUT = Path("/state/cut")       # when
BOARD, MANY = "FW-0101", 10_000


def sends(seconds, a_second=20):
    """Each reading with a number of its own, and when it was sent."""
    kept = json.loads(KEPT.read_text()) if KEPT.exists() else {}
    with AtSite(SENDER) as d:
        end = time.time() + seconds
        for n in itertools.count(len(kept)):
            if time.time() > end:
                break
            kept[n] = time.time()
            assert d.says(f"d2c/{SENDER}/telemetry", json.dumps({"n": n}).encode()) == TAKEN
            time.sleep(1 / a_second)
    KEPT.write_text(json.dumps(kept))
    return kept


def delays(cloud, kept, since):
    """How long each of those from `since` on took from the device to the cloud's database, the shortest first."""
    return sorted(float(at) - kept[int(n)] for n, at in cloud.db.execute(
        "SELECT value, extract(epoch FROM min(received_at)) FROM telemetry.reading WHERE serial = %s AND name = 'n' "
        "AND value >= %s GROUP BY value", (SENDER, since)))


def has(cloud, serial=SENDER):
    return {int(n): (count, at) for n, count, at in cloud.db.execute(
        "SELECT value, count(*), min(extract(epoch FROM at)) FROM telemetry.reading WHERE serial = %s AND name = 'n' "
        "GROUP BY value", (serial,))}


def event_loads(cloud):
    return cloud.one("SELECT count(DISTINCT value) FROM telemetry.reading WHERE serial = %s AND name = 'event_load'", SENDER)


@pytest.mark.before
def test_the_site_has_a_store(cloud):
    KEPT.unlink(missing_ok=True)
    gateway_is_released(cloud)
    until(lambda: the_site(cloud)["by_store"], timeout=LISTED_S)
    for serial, access in ((SENDER, "released"), (NEW, "limited")):
        cloud.db.execute("INSERT INTO platform.device (serial, expected, site, access) VALUES (%s, true, 'site-1', %s)",
                         (serial, access))
    until(lambda: on_the_list(cloud, SENDER) and on_the_list(cloud, NEW) is not None, timeout=LISTED_S)
    assert cloud.operator.ask("PUT", "/sites/site-1/live", {"minutes": 60}) == ("done", None)
    until(lambda: the_site(cloud)["live"], timeout=LISTED_S)        # somebody looks at it, before the cut and after
    kept = sends(5)
    until(lambda: len(has(cloud)) == len(kept), timeout=30)
    took = delays(cloud, kept, 0)
    print(f"live: from the device to the database in {took[len(took) // 2]:.2f} s, and {took[-1]:.2f} s at most")
    assert took[-1] < 1.5
    # The tests before may have held the whole fleet.
    until(lambda: cloud.one("SELECT max(at) > now() - interval '7 seconds' FROM telemetry.reading WHERE serial = %s", BOARD),
          timeout=60)


@pytest.mark.cut
def test_the_devices_notice_nothing(cloud):
    CUT.touch()
    before = len(has(cloud))
    sends(20)
    time.sleep(1)
    assert len(has(cloud)) == before        # it is really cut


@pytest.mark.more
def test_nor_after_the_store_was_started_again(cloud):
    """And 10,000 more, whose names nobody checks, so that it takes the store a while when the link is back."""
    with AtSite(SENDER) as d:
        for i in range(MANY):
            last = d.mqtt.publish(f"d2c/{SENDER}/event", json.dumps({"load": i}).encode(), 1)
            if i % 50 == 49:
                time.sleep(0.05)        # 1,000 a second
        last.wait_for_publish(60)
        assert last.is_published()
    sends(20)


@pytest.mark.back
def test_no_reading_is_missing_or_twice_and_a_new_device_neednt_wait(cloud):
    """The link is back."""
    body = json.dumps({"v": 1, "req": "0123abce", "serial": NEW, "app": {"version": "1.0.0"},
                       "client": {"version": "0.0.0", "tls": "1.3", "mqtt": "5", "max_packet": 4096}, "platform": {"model": "x"},
                       "config": {"model": "recon", "domains": 16, "domain_bytes": 512, "local_edits": False, "audit_events": 32,
                                  "max_packet": 1920, "state": "a1a061e3e9e25c1f9ffc19c037de3299"}}).encode()
    kept = json.loads(KEPT.read_text())
    with AtSite(NEW) as d:
        d.listens(f"c2d/{NEW}/#")
        d.says(f"d2c/{NEW}/register", body)
        assert d.heard.get(timeout=120)[0] == f"c2d/{NEW}/register/ack"
    waits = MANY - event_loads(cloud)
    now = sends(10)                 # new ones pass those that still wait
    until(lambda: max(has(cloud)) == len(now) - 1, timeout=10)
    took = delays(cloud, now, len(kept))
    print(f"new ones beside a backlog of {waits}: {took[len(took) // 2]:.2f} s, and {took[-1]:.2f} s at most")
    assert len(took) == len(now) - len(kept) and took[-1] < 2
    kept = json.loads(KEPT.read_text())
    until(lambda: event_loads(cloud) == MANY, timeout=60)
    assert cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s AND name = 'event_load'", SENDER) == MANY
    after, drained = cloud.db.execute(
        "SELECT extract(epoch FROM r.received_at - min(s.received_at)), "
        "extract(epoch FROM max(s.received_at) - min(s.received_at)) "
        "FROM telemetry.site_reading s, platform.registration r WHERE r.serial = %s AND s.gateway = %s AND s.received_at > %s "
        "GROUP BY r.received_at", (NEW, GATEWAY, datetime.fromtimestamp(CUT.stat().st_mtime, UTC))).fetchone()
    print(f"the backlog came in {drained:.2f} s, and the new device's registration {after:.2f} s after its beginning")
    assert after < 2
    got = until(lambda: len(h := has(cloud)) >= len(kept) and h, timeout=60)
    assert set(got) == set(map(int, kept)) and {n for n, _ in got.values()} == {1}
    late = max(abs(float(at) - kept[str(n)]) for n, (_, at) in got.items())
    assert late < 2, "each has the time that it came at the site"


@pytest.mark.back
def test_the_real_board_lost_nothing_either(cloud):
    """It sends one each 5 seconds or so: no hole in its chart since the cut is as long as that was."""
    hole = cloud.one("SELECT max(extract(epoch FROM at - was)) FROM (SELECT at, lag(at) OVER (ORDER BY at) AS was FROM "
                     "telemetry.reading WHERE serial = %s AND name = 'temp_mc' AND at > to_timestamp(%s)) x",
                     BOARD, CUT.stat().st_mtime - 10)
    assert hole and hole < 20
    assert not {"readings_lost", "readings_apart", "store_is_a_copy", "no_store"} & cloud.alarms(GATEWAY).keys()
    assert cloud.operator.ask("PUT", "/sites/site-1/live", {"minutes": 0}) == ("done", None)
    until(lambda: the_site(cloud)["live_until"] is None)
    for serial in (SENDER, NEW):
        cloud.db.execute("UPDATE platform.device SET site = NULL WHERE serial = %s", (serial,))
    until(lambda: on_the_list(cloud, SENDER) is False, timeout=LISTED_S)
