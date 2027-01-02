"""A site whose devices reach the cloud through its gateway: the cloud's side (docs/site.md, section 5). The gateway here is in
Python, and plays the forwarder, the site's broker and its program: so a test can also make it do what a real one wouldn't."""

import itertools
import queue
import random
import ssl
import time
from types import SimpleNamespace

import dcbor
import pytest
import recon
from conftest import signed, until
from model_device import ModelDevice

# As the client's schemas have them: the model's own `fwd` is older, and it has no `site`.
recon.schema("fwd", 1, {"rules": (list, False)})
recon.schema("site", 1, {"site": (str, True), "gateways": (dict, True), "devices": (dict, True)})
LIMITED = ("register", "cfg/", "health", "fw/get")


class Gateway(ModelDevice):
    def __init__(self, serial, more=()):
        super().__init__(serial, signed(serial), more=("fwd", "site", *more))
        self.core.limits = recon.Limits(domain_bytes=3900)
        self.boards, self.refused, self.batch_answers = {}, [], queue.Queue()
        self.uses = None            # the list that the site's broker has
        self.program_runs = True    # what gives the broker a new list, and says so

    def _message(self, client, userdata, message):
        kind = message.topic.split("/", 2)[2]
        if kind.startswith("fwd/"):
            _, serial, rest = kind.split("/", 2)
            if (serial, rest) == ("site", "batch/ack"):
                self.batch_answers.put(message.payload)
            elif serial in self.boards:
                self.boards[serial].hears(rest, message.payload)
            return
        super()._message(client, userdata, message)
        self.take_the_list()

    def take_the_list(self):
        new = self.core.flash["domains"]["site"]["content"]
        if not self.program_runs or new in (recon.EMPTY, self.uses):
            return
        before, self.uses = self.devices(), new
        self.state()
        for serial, board in self.boards.items():
            old, now = before.get(serial), self.devices().get(serial)
            if now != old and not now:      # new here, held, or gone. A release needs no new connection
                board.connection_ends(back=now is not None)

    def devices(self):
        return dcbor.decode(self.uses)["devices"] if self.uses else {}

    def state(self, **more):
        self.publish("fwd/site/state", dcbor.encode({"v": 1, "at": None, "list": self.uses and recon.h(self.uses),
                                                     "devices": {"connected": len(self.boards)}, **more}), 1)

    def carry(self, serial, rest, body, qos):
        """The site's broker, by its list, and then the forwarder."""
        rights = self.devices().get(serial)
        if rights is None or not (rights or rest.startswith(LIMITED)):
            self.refused.append((serial, rest))
        else:
            self.publish(f"fwd/{serial}/{rest}", body, qos)


class Board(ModelDevice):
    """A device whose only connection is to its site's broker."""

    def __init__(self, serial, gateway):
        super().__init__(serial, ssl.create_default_context())
        self.mqtt = SimpleNamespace(
            publish=lambda topic, body, qos: self.gateway.carry(serial, topic.split("/", 2)[2], body, qos))
        self.plug_in(gateway)

    def plug_in(self, gateway):
        self.gateway = gateway
        gateway.boards[self.serial] = self
        self._begin()

    def hears(self, rest, payload):
        self._message(None, None, SimpleNamespace(topic=f"c2d/{self.serial}/{rest}", payload=payload))

    def connection_ends(self, back):
        self._gone(0)
        if back:
            self._begin()


names = itertools.count(random.randrange(10**9))        # of two files at once, and on an installation that was kept


@pytest.fixture
def site(cloud):
    """site(2): a released gateway and two boards of its site, connected, and registered but not released."""
    made = []

    def make(boards=1, more=()):
        n = next(names)
        name, serial = f"t-site-{n}", f"T-GW-{n}"
        cloud.db.execute("INSERT INTO platform.site (name) VALUES (%s)", (name,))
        cloud.db.execute("INSERT INTO platform.device (serial, expected, site, gateway) VALUES (%s, true, %s, true)",
                         (serial, name))
        for b in range(1, boards + 1):
            cloud.db.execute("INSERT INTO platform.device (serial, expected, site) VALUES (%s, true, %s)", (f"T-B-{n}-{b}", name))
        gateway = Gateway(serial, more)
        made.append(gateway)
        gateway.start()
        until(lambda: gateway.answer)
        cloud.released(serial)
        until(lambda: gateway.answer == "stored" and gateway.uses)
        out = SimpleNamespace(name=name, gateway=gateway, boards=[Board(f"T-B-{n}-{b}", gateway) for b in range(1, boards + 1)])
        until(lambda: all(b.answer == "hold" for b in out.boards))
        return out
    yield make
    for g in made:
        g.stop()


def released(cloud, board):
    cloud.released(board.serial)
    until(lambda: board.answer == "stored")
    return board


def seen(cloud, serial):
    return cloud.operator("GET", f"/devices/{serial}")[1]


def readings(cloud, serial):
    return cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s", serial)


def move(cloud, serial, to):
    return cloud.releaser.ask("PUT", f"/devices/{serial}/site", {"site": to, "reason": "a test"})


def earlier(cloud, gateway, minutes):
    """As if all that we know of the site were older."""
    cloud.db.execute("UPDATE platform.site_state SET list_at = list_at - make_interval(mins => %s), "
                     "received_at = received_at - make_interval(mins => %s) WHERE gateway = %s",
                     (minutes, minutes, gateway.serial))
    cloud.db.execute("UPDATE platform.registration SET received_at = received_at - make_interval(mins => %s) WHERE serial = %s",
                     (minutes, gateway.serial))


def test_everything_goes_by_the_way_that_a_device_came(cloud, site):
    s = site()
    g, b = s.gateway, s.boards[0]
    assert g.content("fwd")["rules"][0] == {"name": "register", "dir": "up", "from": "+/register", "to": "{1}/register"}
    assert dcbor.decode(g.uses) == {"site": s.name, "gateways": {g.serial: {}}, "devices": {b.serial: {}}}
    released(cloud, b)
    assert g.devices() == {b.serial: {"released": True}}
    assert b.content("telemetry") == {"enabled": True, "interval_s": 5}
    b.publish("telemetry", {"temp_mc": 21000})
    until(lambda: readings(cloud, b.serial) == 1)
    ident = cloud.command(b.serial, {"do": "ping"})
    until(lambda: cloud.command_state(b.serial, ident)["state"] == "answered")
    cloud.restart(b.serial)
    assert b.orders.get(timeout=5)["op"] == "restart"
    d = seen(cloud, b.serial)
    assert (d["site"], d["via"], d["gateway"], d["online"]) == (s.name, g.serial, False, True)
    assert g.refused == [] and not cloud.alarms(b.serial) and not cloud.alarms(g.serial)
    d = seen(cloud, g.serial)
    assert (d["site"], d["via"], d["gateway"]) == (s.name, None, True)


def test_stored_never_comes_before_the_list(cloud, site):
    """Otherwise the site's broker would refuse the first readings."""
    s = site()
    g, b = s.gateway, s.boards[0]
    g.program_runs = False
    cloud.released(b.serial)
    until(lambda: b.content("telemetry"))
    until(lambda: dcbor.decode(g.core.flash["domains"]["site"]["content"])["devices"][b.serial])
    time.sleep(2)
    assert b.answer == "hold" and seen(cloud, b.serial)["registration"]["answer"] == "hold"
    g.program_runs = True
    g.take_the_list()
    until(lambda: b.answer == "stored")


def test_a_state_from_before_the_hold_doesnt_count(cloud, site):
    """Released, held and released: the list is the first one again, and the last state names it. But the site may be using
    the one in between."""
    s = site()
    g, b = s.gateway, released(cloud, s.boards[0])
    first = g.uses
    g.program_runs = False
    assert cloud.change(b.serial, "hold") == ("done", None)
    until(lambda: not dcbor.decode(g.core.flash["domains"]["site"]["content"])["devices"][b.serial])
    cloud.released(b.serial)
    until(lambda: g.core.flash["domains"]["site"]["content"] == first)
    time.sleep(2)
    assert b.answer == "hold"
    g.state()
    until(lambda: b.answer == "stored")


def test_a_gateway_speaks_for_no_device_of_another_site(cloud, site):
    mine, other = site(), site()
    victim, bad = released(cloud, mine.boards[0]), other.gateway
    before = cloud.one("SELECT (registration, access, site, seen_at)::text FROM platform.device WHERE serial = %s", victim.serial)
    for serial in (victim.serial, mine.gateway.serial, "DEMO-0001", "T-NEVER-SEEN"):
        bad.publish(f"fwd/{serial}/register", victim.registration(victim.core.limits.announce(), serial=serial), 1)
        bad.publish(f"fwd/{serial}/telemetry", {"temp_mc": 99}, 1)
    until(lambda: cloud.alarms(bad.serial).get("not_its_device", {}).get("count") == 8)
    assert before == cloud.one("SELECT (registration, access, site, seen_at)::text FROM platform.device WHERE serial = %s",
                               victim.serial)
    assert readings(cloud, victim.serial) == 0 and not cloud.alarms(victim.serial)
    assert seen(cloud, "DEMO-0001")["via"] is None
    assert cloud.operator("GET", "/devices/T-NEVER-SEEN")[0] == 404
    # Only an alarm: a healthy gateway may do it for a moment, when a device has been moved.
    assert seen(cloud, bad.serial)["access"] == "released"


def test_a_device_that_is_no_gateway_speaks_for_nobody(cloud, device, site):
    b = released(cloud, site().boards[0])
    d = device("T-NO-GW")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    d.publish(f"fwd/{b.serial}/telemetry", {"temp_mc": 99}, 1)
    d.publish("fwd/site/state", dcbor.encode({"v": 1, "at": None, "list": None, "devices": {"connected": 0}}), 1)
    until(lambda: {"not_its_device", "invalid_message"} <= cloud.alarms(d.serial).keys())
    assert readings(cloud, b.serial) == 0


def test_a_held_device_is_held_whatever_its_site_does(cloud, site):
    s = site()
    g, b = s.gateway, released(cloud, s.boards[0])
    g.program_runs = False
    assert cloud.change(b.serial, "hold") == ("done", None)
    until(lambda: b.answer == "hold")           # told at once, before any list
    g.publish(f"fwd/{b.serial}/telemetry", {"temp_mc": 1}, 1)
    g.publish(f"fwd/{b.serial}/health", b"no report", 1)
    until(lambda: "invalid_message" in cloud.alarms(b.serial))      # so the one before it has been handled too
    assert cloud.alarms(b.serial)["invalid_message"]["detail"].endswith(f"by {g.serial}")
    assert readings(cloud, b.serial) == 0
    g.program_runs = True
    until(lambda: (g.take_the_list(), g.devices())[1] == {b.serial: {}})


def test_one_that_is_shut_out_is_off_the_list(cloud, site):
    s = site(2)
    g, (bad, good) = s.gateway, s.boards
    released(cloud, bad), released(cloud, good)
    registered = seen(cloud, good.serial)["registration"]["req"]
    assert cloud.change(bad.serial, "block") == ("done", None)
    until(lambda: g.devices() == {good.serial: {"released": True}})
    g.publish(f"fwd/{bad.serial}/register", bad.registration(bad.core.limits.announce()), 1)
    good.publish("telemetry", {"temp_mc": 2}, 1)
    until(lambda: readings(cloud, good.serial) == 1)
    assert bad.answer is None and not seen(cloud, bad.serial)["online"]
    assert seen(cloud, good.serial)["registration"]["req"] == registered       # it noticed nothing
    assert cloud.change(bad.serial, "unblock") == ("done", None)
    until(lambda: bad.answer == "hold")
    released(cloud, bad)


def test_a_held_gateway_holds_its_site(cloud, site):
    s = site()
    g, b = s.gateway, released(cloud, s.boards[0])
    registered = seen(cloud, b.serial)["registration"]["req"]
    assert cloud.change(g.serial, "hold") == ("done", None)
    until(lambda: g.answer == "hold" and not seen(cloud, b.serial)["online"])
    ident = cloud.command(b.serial, {"do": "ping"})
    b.publish("telemetry", {"temp_mc": 1}, 1)
    until(lambda: "refused_publish" in cloud.alarms(g.serial))
    assert readings(cloud, b.serial) == 0 and cloud.command_state(b.serial, ident)["state"] == "waiting"
    # The devices at the site never lost their connection, so they don't register again.
    cloud.released(g.serial)
    until(lambda: cloud.command_state(b.serial, ident)["state"] == "answered", timeout=30)
    d = seen(cloud, b.serial)
    assert d["online"] and d["registration"]["req"] == registered


def test_a_device_moves_to_another_site(cloud, site):
    old, new = site(), site()
    b = released(cloud, old.boards[0])
    assert move(cloud, b.serial, new.name) == ("done", None)
    d = seen(cloud, b.serial)
    assert (d["site"], d["online"], d["access"], d["registration"]["answer"]) == (new.name, False, "released", "hold")
    ident = cloud.command(b.serial, {"do": "ping"})
    until(lambda: old.gateway.devices() == {} and b.serial in new.gateway.devices())
    old.gateway.publish(f"fwd/{b.serial}/telemetry", {"temp_mc": 1}, 1)     # its last one, late
    until(lambda: "not_its_device" in cloud.alarms(old.gateway.serial))
    assert readings(cloud, b.serial) == 0 and cloud.command_state(b.serial, ident)["state"] == "waiting"
    b.plug_in(new.gateway)
    until(lambda: b.answer == "stored")
    until(lambda: cloud.command_state(b.serial, ident)["state"] == "answered")
    assert seen(cloud, b.serial)["via"] == new.gateway.serial
    done = next(a for a in cloud.operator("GET", f"/audit?serial={b.serial}&limit=200")[1] if a["action"] == "move_done")
    assert (done["actor"], done["detail"]["site"], done["detail"]["reason"]) == ("releaser", new.name, "a test")


def test_moved_there_and_back_it_goes_on(cloud, site):
    s, other = site(), site()
    b = released(cloud, s.boards[0])
    assert move(cloud, b.serial, other.name) == move(cloud, b.serial, s.name) == ("done", None)
    until(lambda: s.gateway.devices() == {b.serial: {"released": True}} and b.answer == "stored")
    ident = cloud.command(b.serial, {"do": "ping"})
    until(lambda: cloud.command_state(b.serial, ident)["state"] == "answered")


def test_a_device_leaves_its_site_and_comes_directly(cloud, device, site):
    s = site()
    b = released(cloud, s.boards[0])
    assert move(cloud, b.serial, None) == ("done", None)
    until(lambda: s.gateway.devices() == {})
    d = device(b.serial)
    until(lambda: d.answer == "stored")
    now = seen(cloud, b.serial)
    assert (now["site"], now["via"], now["online"]) == (None, None, True)


def test_the_same_registration_by_another_way_is_a_new_question(cloud, device, site):
    s = site()
    s.gateway.program_runs = False
    d = device(s.boards[0].serial)
    released(cloud, d)          # directly, so no list has to come first
    assert seen(cloud, d.serial)["via"] is None
    s.gateway.publish(f"fwd/{d.serial}/register", d.registered_as, 1)
    until(lambda: seen(cloud, d.serial)["via"] == s.gateway.serial)
    assert seen(cloud, d.serial)["registration"]["answer"] == "hold"


def test_what_cant_be_moved(cloud, site):
    s = site()
    b = s.boards[0].serial
    assert cloud.operator("PUT", f"/devices/{b}/site", {"site": None, "reason": "x"})[0] == 403
    assert cloud.releaser("PUT", f"/devices/{b}/site", {"site": "a/b", "reason": "x"})[0] == 422
    assert cloud.releaser("PUT", f"/devices/{b}/site", {"reason": "x"})[0] == 422
    assert move(cloud, b, "no-such-site") == ("failed", "No such site")
    assert move(cloud, s.gateway.serial, None) == ("failed", "It is a gateway, and stays at its site")
    cloud.db.execute("INSERT INTO platform.device (serial, expected) VALUES ('site', true) ON CONFLICT DO NOTHING")
    assert move(cloud, "site", s.name) == ("failed", "A device with this name can't be at a site")


def test_many_releases_make_few_lists(cloud, site):
    s = site(8)

    def lists():
        return cloud.one("SELECT count(*) FROM platform.audit WHERE serial = %s AND action = 'list_made'", s.gateway.serial)
    before = lists()

    def batch(who, action):
        assert who("POST", "/batches", {"action": action, "reason": "x", "per_second": 100,
                                        "devices": [b.serial for b in s.boards]})[0] == 202
    batch(cloud.releaser, "release")
    until(lambda: all(b.answer == "stored" for b in s.boards), timeout=20)
    assert lists() - before <= 3 and s.gateway.refused == []
    batch(cloud.operator, "hold")
    until(lambda: all(b.answer == "hold" for b in s.boards) and not any(s.gateway.devices().values()))
    assert lists() - before <= 4


def test_a_gateways_word_holds_nobody(cloud, site):
    """What a device's own connection would hold it for (ACC-11): here we only have the gateway's word that it was this one."""
    s = site()
    b = released(cloud, s.boards[0])
    s.gateway.publish(f"fwd/{b.serial}/register", b.registration(b.core.limits.announce(), serial="DEMO-0001"), 1)
    until(lambda: "serial_mismatch" in cloud.alarms(b.serial))
    assert cloud.alarms(b.serial)["serial_mismatch"]["detail"] == f"it registers as DEMO-0001, by {s.gateway.serial}"
    assert seen(cloud, b.serial)["access"] == "released"


def test_the_list_is_the_clouds_own(cloud, site):
    s = site()
    g, b = s.gateway, s.boards[0]
    ours = g.uses
    theirs = dcbor.decode(ours) | {"devices": {b.serial: {"released": True}, "T-SMUGGLED": {"released": True}}}
    assert cloud.configure(g.serial, theirs, "site")[0] == "failed"
    # Somebody at the site changes it all the same.
    g.edit("site", theirs)
    g.take_the_list()
    until(lambda: cloud.domain(g.serial, "site")["status"] == "drifted")
    assert g.uses != ours and b.answer == "hold"
    g.publish("fwd/T-SMUGGLED/register", b.registration(b.core.limits.announce(), serial="T-SMUGGLED"), 1)
    until(lambda: "not_its_device" in cloud.alarms(g.serial))
    earlier(cloud, g, 2)
    until(lambda: "site_list" in cloud.alarms(g.serial))
    decide = {"reported": cloud.domain(g.serial, "site")["reported"]}
    path = f"/devices/{g.serial}/config/site/resolve"
    assert cloud.operator.ask("POST", path, {"how": "adopt", **decide})[0] == "failed"
    assert cloud.operator.ask("POST", path, {"how": "revert", **decide}) == ("done", None)
    until(lambda: g.uses == ours)
    until(lambda: cloud.alarms(g.serial)["site_list"]["detail"].startswith("Over, it uses our list now"))
    # Once more, before anybody has closed it.
    g.edit("site", theirs)
    g.take_the_list()
    until(lambda: cloud.domain(g.serial, "site")["status"] == "drifted")
    earlier(cloud, g, 2)
    again = until(lambda: (x := cloud.alarms(g.serial)["site_list"])["detail"].startswith("its site uses another") and x)
    assert again["count"] == 2
    time.sleep(5)           # LOOK_S is 2 here: it goes on, and is counted once
    assert cloud.alarms(g.serial)["site_list"]["count"] == 2


def test_a_list_that_is_too_large_isnt_over_while_the_site_uses_the_old_one(cloud, site):
    s = site()
    g, many = s.gateway, [f"T-LARGE-{s.boards[0].serial[4:]}-{n:03}" for n in range(300)]
    try:
        cloud.db.execute("INSERT INTO platform.device (serial, expected, site) SELECT x, true, %s FROM unnest(%s::text[]) AS x",
                         (s.name, many))
        until(lambda: "can't be sent" in cloud.alarms(g.serial).get("site_list", {"detail": ""})["detail"])
        heard = "SELECT received_at FROM platform.site_state WHERE gateway = %s"
        before = cloud.one(heard, g.serial)
        g.state()
        until(lambda: cloud.one(heard, g.serial) != before)
        assert "Over" not in cloud.alarms(g.serial)["site_list"]["detail"]
    finally:
        cloud.db.execute("UPDATE platform.device SET site = NULL WHERE serial = ANY(%s)", (many,))
    time.sleep(3)           # the worker has the old list again, and nothing to send
    g.state()
    until(lambda: cloud.alarms(g.serial)["site_list"]["detail"].startswith("Over, it uses our list now"))


def test_a_site_that_says_nothing_any_more(cloud, site):
    g = site().gateway
    earlier(cloud, g, 39)
    time.sleep(5)           # LOOK_S is 2 here
    assert not cloud.alarms(g.serial)
    earlier(cloud, g, 2)
    until(lambda: "no_site_state" in cloud.alarms(g.serial))
    g.state()
    until(lambda: cloud.alarms(g.serial)["no_site_state"]["detail"].startswith("Over, heard again"))
    earlier(cloud, g, 41)   # once more, before anybody has closed it
    again = until(lambda: (x := cloud.alarms(g.serial)["no_site_state"])["detail"].startswith("it is connected") and x)
    assert again["count"] == 2


def test_what_the_sites_broker_refused_is_an_alarm(cloud, site):
    s = site()
    g, b = s.gateway, s.boards[0]

    def says(count, *last):
        g.state(devices={"connected": 0, "denied": {"count": count} | ({"last": list(last)} if last else {})})
        until(lambda: next(x for x in cloud.operator("GET", "/sites?limit=200")[1] if x["name"] == s.name)["denied"]
              == {"count": count, "last": list(last)})
        return cloud.alarms(g.serial).get("denied_at_site", {"count": 0, "detail": ""})
    assert says(0)["count"] == 0
    a = says(3, b.serial)
    assert a["count"] == 1 and "refused 3 messages" in a["detail"] and b.serial in a["detail"]
    assert says(3, b.serial)["count"] == 1          # the same again
    a = says(5, b.serial)
    assert a["count"] == 2 and "refused 2 messages" in a["detail"]
    assert says(0)["count"] == 2                    # the site's program started again
    assert "refused 1 messages" in says(1, b.serial)["detail"]
    # Its gateway's word: nobody is held for it.
    assert seen(cloud, g.serial)["access"] == "released" and not cloud.alarms(b.serial)


def test_the_page_can_show_who_isnt_there(cloud, site):
    s = site()
    s.gateway.state(devices={"connected": 0, "away": [{"serial": "T-NEVER"}, {"serial": s.boards[0].serial, "last_s": 7200}],
                             "away_more": 3})
    got = until(lambda: next((x for x in cloud.operator("GET", "/sites?limit=200")[1]
                              if x["name"] == s.name and x["away_more"]), None))
    assert [(a["serial"], a["last_at"] is None) for a in got["away"]] == [("T-NEVER", True), (s.boards[0].serial, False)]
    assert got["denied"] is None                    # it can't tell


@pytest.mark.parametrize("rest, body", [
    ("site/state", b"{}"), ("site/state", dcbor.encode({"v": 2, "at": None, "list": None, "devices": {"connected": 0}})),
    ("site/state", dcbor.encode([1])), ("site/state", b"\xa0" * 20000), ("site/batch", dcbor.encode({"v": 1})), ("site", b""),
    ("x y/register", b"{}")])
def test_what_no_gateway_should_send(cloud, site, rest, body):
    g = site(0).gateway
    g.publish(f"fwd/{rest}", body, 1)
    until(lambda: "invalid_message" in cloud.alarms(g.serial))
    g.state(devices={"connected": 0, "refused": [{"serial": "T-AT-THE-DOOR", "since_s": 5, "last_s": 1}]})
    until(lambda: cloud.one("SELECT body->'devices'->'refused'->0->>'serial' FROM platform.site_state WHERE gateway = %s",
                            g.serial) == "T-AT-THE-DOOR")
