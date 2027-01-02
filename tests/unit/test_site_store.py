"""The store of a site's gateway (docs/site.md, section 4.1), alone: no broker, and a clock of our own."""

import itertools
import json

import dcbor
import pytest
from site_store import MOST_BATCH, MOST_WINDOW, WINDOW, Disk, Got, Sender, match, settings, wait_of

from demo.contract import Invalid, cbor_as_json, check

TOPICS = {"+/telemetry": 5000, "+/event": 250}
mids = itertools.count(1)


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def disk(tmp_path, clock):
    return Disk(tmp_path / "store.db", 10_000_000, clock)


def got(serial="SN-1", value=1, rest="telemetry", **more):
    body = value if isinstance(value, bytes) else json.dumps({"temp_mc": value}).encode()
    return Got(next(mids), more.pop("again", False), f"{serial}/{rest}", body, **more)


class Cloud:
    """What the sender sends, and the answers to it."""

    def __init__(self, disk, clock):
        self.disk, self.clock, self.sent = disk, clock, []
        self.sender = Sender(disk, self.send, clock, chance=lambda: 0.0)
        self.sender.topics = TOPICS

    def send(self, body, expires_s):
        check("site/batch", cbor_as_json(dcbor.decode(body)))
        assert len(body) <= MOST_BATCH and expires_s > 0
        self.sent.append(body)
        return len(self.sent)           # the message's number

    def step(self, after=0.0):
        """What it sends now."""
        self.clock.now += after
        n = len(self.sent)
        self.sender.step()
        return [dcbor.decode(b) for b in self.sent[n:]]

    def answers(self, batch, **why):
        answer = {"v": 1, "store": batch["store"], "id": batch["id"]}
        if why:
            answer["refused"] = [{"seq": int(s[1:]), "why": w} for s, w in why.items()]
        self.sender.answer(dcbor.encode(answer))


@pytest.fixture
def cloud(disk, clock):
    return Cloud(disk, clock)


def values(batch):
    return [json.loads(r[3])["temp_mc"] for r in batch["readings"]]


def test_a_reading_waits_for_others_and_is_deleted_only_with_the_answer(disk, cloud, clock):
    disk.take([got(value=1)])
    first = clock.now
    assert cloud.step(4.9) == []
    disk.take([got(value=2, kind="application/json")])
    [b] = cloud.step(0.2)
    assert values(b) == [1, 2] and b["readings"][0][1:3] == ["SN-1/telemetry", int(first * 1000)]
    assert [len(r) for r in b["readings"]] == [4, 5]
    assert disk.waiting == 2
    cloud.answers(b)
    assert disk.waiting == 0 and cloud.step(100) == []


def test_an_event_hardly_waits(disk, cloud):
    disk.take([got(value=1), got(value=2, rest="event")])
    assert cloud.step(0.2) == []
    assert values(cloud.step(0.1)[0]) == [2, 1]         # the one that is due first, and what fits with it


def test_a_backlog_goes_in_full_batches_four_at_a_time(disk, cloud):
    """However fast the link is: the rest of the forwarder's window is the devices'."""
    cloud.sender.window = 10 * MOST_BATCH
    disk.take([got(value=n) for n in range(5000)])
    sent = cloud.step(5)
    assert len(sent) == 4 and all(len(b) > 0.9 * MOST_BATCH for b in cloud.sent)
    assert sum(map(values, sent), []) == list(range(sum(len(b["readings"]) for b in sent)))
    assert cloud.step(1) == []
    cloud.answers(sent[2])
    assert len(cloud.step()) == 1


def test_a_backlog_comes_whole_and_faster_while_the_answers_are_quick(disk, cloud, clock):
    disk.take([got(value=n) for n in range(5000)])
    clock.now += 7200
    seen, steps = [], 0
    sent = cloud.step()
    while sent:
        steps += 1
        clock.now += 0.1
        for b in sent:
            cloud.answers(b)
            seen += values(b)
        sent = cloud.step()
    assert seen == list(range(5000)) and disk.waiting == 0
    assert steps < 40 and len(cloud.sent[-2]) > 0.9 * MOST_BATCH


def kinds(cloud):
    """Bytes on their way: in all, and of old readings."""
    return [sum(len(f.body) for f in cloud.sender.flights.values() if f.old or not old) for old in (False, True)]


def test_a_new_reading_passes_a_backlog(disk, cloud, clock):
    """After an outage: without this a new one waited behind 20,000 old ones."""
    disk.take([got(value=n) for n in range(20000)])
    clock.now += 7200
    disk.take([got("SN-2", -1)])
    assert all(-1 not in values(b) for b in cloud.step())           # its wait isn't over
    disk.take([got("SN-3", -2, "event")])
    [b] = cloud.step(0.3)
    assert values(b) == [-2, -1]                                    # at once, though old ones are on their way


def test_what_was_just_missed_goes_before_the_history(disk, cloud, clock):
    disk.take([got(value=n) for n in range(300)])
    clock.now += 7200
    disk.take([got(value=n) for n in range(1000, 1300)])
    clock.now += 60
    disk.take([got(value=5000, rest="event")])
    order = []
    while sent := cloud.step(0.25):
        for b in sent:
            order += values(b)
            cloud.answers(b)
    assert order == [5000, *range(1000, 1300), *range(300)]


def test_old_ones_take_half_of_what_may_be_on_its_way(disk, cloud, clock):
    assert WINDOW == 14000 and MOST_WINDOW == 56000
    disk.take([got(value=n) for n in range(20000)])
    clock.now += 7200
    cloud.step()
    assert 0.8 * WINDOW / 2 < kinds(cloud)[1] <= WINDOW / 2
    disk.take([got("SN-2", n) for n in range(1000)])
    cloud.step()
    assert 0.8 * WINDOW < kinds(cloud)[0] <= WINDOW


def one_batch(cloud, disk, took):
    disk.take([got(rest="event")])
    [b] = cloud.step(0.3)
    cloud.clock.now += took
    cloud.answers(b)
    return cloud.sender.window


def test_how_much_is_on_its_way_follows_the_answers(disk, cloud):
    assert one_batch(cloud, disk, 0.2) == WINDOW + 1000
    assert one_batch(cloud, disk, 1.5) == (WINDOW + 1000) // 2
    assert [one_batch(cloud, disk, 3) for _ in range(5)][-1] == 4000
    assert [one_batch(cloud, disk, 0.2) for _ in range(60)][-1] == MOST_WINDOW


def test_a_far_link_isnt_a_slow_one(disk, cloud):
    """Over a satellite the best answer takes longer than half a second."""
    assert one_batch(cloud, disk, 0.9) == WINDOW + 1000
    assert one_batch(cloud, disk, 1.7) == WINDOW + 2000
    assert one_batch(cloud, disk, 1.9) == (WINDOW + 2000) // 2


def test_a_full_link_never_becomes_the_measure(disk, cloud, clock):
    """What is slow is told by the quickest answer of the last ten minutes, and not by whichever came after it was forgotten."""
    assert one_batch(cloud, disk, 0.6) == WINDOW + 1000
    for _ in range(40):
        one_batch(cloud, disk, 0.7)
        clock.now += 30
        before = cloud.sender.window
        assert one_batch(cloud, disk, 1.6) == max(4000, before // 2)
    for _ in range(25):             # the way is another one now, over a satellite
        clock.now += 30
        one_batch(cloud, disk, 1.6)
    before = cloud.sender.window
    assert one_batch(cloud, disk, 1.6) == before + 1000


def test_a_large_reading_goes_whatever_the_window_is(disk, cloud, clock):
    cloud.sender.window = 4000
    disk.take([got(value=b"x" * 15000), got(value=b"y" * 15000)])
    clock.now += 7200
    [b] = cloud.step()
    cloud.answers(b)
    assert len(cloud.step()) == 1


def test_batches_that_are_never_answered_dont_stop_the_rest(disk, cloud, clock):
    """A lost one isn't on the link any more. If its bytes counted for ever, nothing else would be sent, and so none be found
    at fault."""
    disk.take([got(value=n) for n in range(150)])
    [b] = cloud.step(5)
    cloud.sender.window = 4000
    disk.take([got("SN-2", -1, "event")])
    assert cloud.step(1) == []
    assert values(cloud.step(12)[0]) == [-1]


def test_new_ones_are_seen_at_once_on_a_slow_link_with_a_backlog(disk, cloud, clock):
    """150 kbit/s, and 0.1 s each way: an hour without the link, and a reading a second since."""
    for n in range(36):
        disk.take([got(value=n * 100 + i) for i in range(100)])
        clock.now += 100
    cloud.sender.topics = {"+/telemetry": 250}
    clock.now += 7200
    free, under_way, late, came = clock.now, [], [], {}
    for tick in range(1200):
        if tick % 20 == 0:
            disk.take([got("SN-2", -tick - 1)])
            came[-tick - 1] = clock.now
        n = len(cloud.sent)
        cloud.step(0.05)
        for body in cloud.sent[n:]:
            free = max(free, clock.now) + len(body) * 8 / 150_000
            under_way.append((free + 0.2, dcbor.decode(body)))
        for _, b in [x for x in under_way if x[0] <= clock.now]:
            late += [clock.now - came[v] for v in values(b) if v in came]
            cloud.answers(b)
        under_way = [x for x in under_way if x[0] > clock.now]
    assert len(late) >= 58 and max(late) < 2 and sorted(late)[len(late) // 2] < 1.2
    assert disk.waiting < 5                 # and the backlog came meanwhile


def test_a_clock_that_is_set_back_stops_nothing(disk, cloud, clock):
    disk.take([got(value=1)])
    clock.now -= 86400
    disk.take([got(value=2)])
    assert sorted(sum((values(b) for b in cloud.step() + cloud.step(5)), [])) == [1, 2]


def test_without_an_answer_the_same_bytes_go_again_and_more_and_more_seldom(disk, cloud):
    disk.take([got()])
    cloud.step(5)
    for wait in (30, 60, 120, 240, 480, 900, 900):
        assert cloud.step(wait - 1) == []
        assert len(cloud.step(1)) == 1
    assert len(set(cloud.sent)) == 1


def test_a_batch_that_nobody_took_goes_again_soon(disk, cloud):
    """The forwarder is away, or has no rule for it. Otherwise it would wait half a minute, and then ever longer."""
    disk.take([got()])
    cloud.step(5)
    for _ in range(20):
        cloud.sender.nobody(len(cloud.sent))
        assert len(cloud.step(1)) == 1
    assert cloud.step(29) == [] and len(cloud.step(1)) == 1


def test_one_that_breaks_the_cloud_doesnt_stop_the_others(disk, cloud, clock):
    disk.take([got(value=n) for n in range(8)])
    bad = 5
    [b] = cloud.step(5)
    done = []
    for n in range(4000):
        disk.take([got("SN-2", 100 + n)]) if n % 10 == 0 else None
        for b in cloud.step(5):
            if bad not in values(b):
                done += values(b)
                cloud.answers(b)
        if disk.aside:
            break
    assert disk.aside == 1 and {0, 1, 2, 3, 4, 6, 7} <= set(done)
    assert [json.loads(p)["temp_mc"] for p, in disk.db.execute("SELECT payload FROM reading WHERE aside = 'unanswered'")] == [bad]


def test_if_nothing_is_answered_no_reading_is_to_blame(disk, cloud):
    disk.take([got(value=n) for n in range(8)])
    cloud.step(5)
    for _ in range(50):
        cloud.step(900)
    assert disk.aside == 0 and len(set(cloud.sent)) == 1


def test_what_the_cloud_refuses_is_set_aside(disk, cloud):
    disk.take([got(value=1), got(value=2), got(value=3)])
    [b] = cloud.step(5)
    cloud.answers(b, **{f"s{b['readings'][1][0]}": "too_large"})
    assert (disk.waiting, disk.aside) == (0, 1) and cloud.step(1000) == []


def test_a_copy_takes_a_new_name_and_sends_all_again(disk, cloud):
    disk.take([got(value=n) for n in range(3)])
    [b] = cloud.step(5)
    cloud.answers(b, **{f"s{b['readings'][0][0]}": "conflict"})
    [again] = cloud.step()
    assert again["store"] != b["store"] and values(again) == [0]
    cloud.answers(b)                    # an answer for another store
    assert disk.waiting == 1
    cloud.answers(again)
    assert disk.waiting == 0


def test_answers_that_arent_ours_change_nothing(disk, cloud):
    disk.take([got()])
    [b] = cloud.step(5)
    for wrong in (b"", b"\xff", dcbor.encode({"v": 2, "store": b["store"], "id": b["id"]}),
                  dcbor.encode({"v": 1, "store": bytes(8), "id": b["id"]}),
                  dcbor.encode({"v": 1, "store": b["store"], "id": b["id"] + 1})):
        cloud.sender.answer(wrong)
    cloud.answers(b, s999="topic")      # not in this batch
    assert disk.waiting == 0 and disk.aside == 0


def test_after_a_power_cut_all_is_there_and_no_name_comes_twice(tmp_path, clock):
    """An answer to a batch from before mustn't count for one from after."""
    names = []
    for life in range(3):
        disk = Disk(tmp_path / "store.db", 10_000_000, clock)
        cloud = Cloud(disk, clock)
        disk.take([got(value=life)])
        clock.now += 60
        [b] = cloud.step()
        names.append((b["store"], b["id"], b["readings"][-1][0]))
        if life == 1:
            cloud.answers(b)            # it has those of both lives
            assert values(b) == [0, 1]
    assert len({n[0] for n in names}) == 1 and len({n[1] for n in names}) == len({n[2] for n in names}) == 3


def test_a_message_that_the_broker_repeats_counts_once(tmp_path, clock):
    """We were stopped between writing it and telling the broker so."""
    first = got(value=1)
    Disk(tmp_path / "store.db", 10_000_000, clock).take([first])
    disk = Disk(tmp_path / "store.db", 10_000_000, clock)
    disk.take([first._replace(again=True), got(value=2)])
    assert disk.waiting == 2
    disk.take([first._replace(again=True, payload=b"{}")])      # the same number, and another message
    disk.take([first])                                          # numbers are used again
    assert disk.waiting == 4


def test_a_damaged_file_is_a_new_store(tmp_path, clock):
    (tmp_path / "store.db").write_bytes(b"no database at all" * 1000)
    disk = Disk(tmp_path / "store.db", 10_000_000, clock)
    disk.take([got()])
    assert disk.waiting == 1 and len(list(tmp_path.glob("store.db.damaged*"))) == 1


def test_a_full_store_drops_the_oldest_of_whoever_takes_most(tmp_path, clock):
    disk = Disk(tmp_path / "store.db", 200_000, clock)
    disk.take([got("SN-1", n) for n in range(20)] + [got("SN-1", n, "event") for n in range(5)])
    for n in range(100):
        disk.take([got("SN-LOUD", n * 100 + i) for i in range(100)])
    left = dict(disk.db.execute("SELECT serial, count(*) FROM reading GROUP BY serial"))
    assert left["SN-1"] == 25 and disk.used <= 200_000 and disk.used_pct > 80
    newest = json.loads(disk.db.execute("SELECT payload FROM reading ORDER BY seq DESC LIMIT 1").fetchone()[0])["temp_mc"]
    assert newest == 9999
    assert disk.dropped["full"] == 10_025 - disk.waiting > 0
    again = Disk(tmp_path / "store.db", 200_000, clock)
    assert (again.used, again.dropped) == (disk.used, disk.dropped)


def test_events_go_last(tmp_path, clock):
    disk = Disk(tmp_path / "store.db", 100_000, clock)
    for n in range(40):
        disk.take([got("SN-1", n * 100 + i, "event") for i in range(20)] + [got("SN-2", i) for i in range(20)])
    kinds = dict(disk.db.execute("SELECT event, count(*) FROM reading GROUP BY event"))
    assert kinds[1] > 20 * kinds.get(0, 0) and disk.used <= 100_000


def test_too_large_and_too_old(disk, cloud):
    disk.take([got(value=b"x" * 16300), got(value=1, lasts_s=3), got(value=2, lasts_s=60)])
    assert disk.dropped["too_large"] == 1 and disk.waiting == 2
    [b] = cloud.step(5)
    assert values(b) == [2] and disk.dropped["expired"] == 1


def test_without_a_clock_there_is_no_time(disk, cloud, clock):
    clock.now = 1000.0
    disk.take([got()])
    [b] = cloud.step(5)
    assert b["readings"][0][2] is None


def test_what_it_says_of_itself(disk, cloud, clock):
    said = disk.says(None)
    assert said["oldest_s"] == 0 and said["delay_ms"] is None
    disk.take([got(), got()])
    clock.now += 100
    said = disk.says(1200)
    check("site/state", cbor_as_json({"v": 1, "at": None, "list": None, "devices": {"connected": 0}, "store": said}))
    assert (said["waiting"], said["oldest_s"], said["delay_ms"], said["set_aside"]) == (2, 100, 1200, 0)


def test_the_delay_is_of_new_readings_only(disk, cloud, clock):
    disk.take([got()])
    [b] = cloud.step(5)
    clock.now += 0.5
    cloud.answers(b)
    assert cloud.sender.delay_ms() == 5500
    clock.now += 61
    assert cloud.sender.delay_ms() is None
    disk.take([got()])
    [b] = cloud.step(3600)              # it was late already when it left
    cloud.answers(b)
    assert cloud.sender.delay_ms() is None


def test_the_clouds_settings(clock):
    good = {"topics": {"+/telemetry": {"wait_ms": 600000, "live_ms": 250}, "+/event": {"wait_ms": 300}}}
    normal, live = {"+/telemetry": 600000, "+/event": 300}, {"+/telemetry": 250, "+/event": 300}
    assert settings(dcbor.encode(good)).waits(clock.now) == normal
    until_then = settings(dcbor.encode(good | {"live_until": int(clock.now) + 60}))
    assert [until_then.waits(clock.now + s) for s in (0, 59, 60)] == [live, live, normal]
    assert until_then.waits(1000.0) == live             # a clock that isn't set can't tell
    for wrong in ({}, {"topics": {}}, {"topics": {"+/#": {"wait_ms": 1}}}, {"topics": {"site/batch": {"wait_ms": 1}}},
                  {"topics": {"+/register": {"wait_ms": 1}}}, {"topics": {"+/+": {"wait_ms": 1}}}, {"x": 1},
                  good | {"live_until": "soon"}):
        with pytest.raises(Invalid):
            settings(dcbor.encode(wrong))


def test_what_waited_goes_at_once_when_the_site_becomes_live(disk, cloud, clock):
    cloud.sender.topics = {"+/telemetry": 60000}
    for n in range(30):
        disk.take([got(value=n)])
        assert cloud.step(1) == []
    cloud.sender.topics = {"+/telemetry": 250}
    first = cloud.step()
    assert sorted(sum(map(values, first), [])) == list(range(30))
    disk.take([got(value=100)])
    assert values(cloud.step(0.3)[0]) == [100]
    cloud.sender.topics = {"+/telemetry": 60000}        # and it is over
    disk.take([got(value=101)])
    assert cloud.step(20) == [] and values(cloud.step(41)[-1]) == [101]


@pytest.mark.parametrize("filter_, topic, fits", [
    ("+/telemetry", "A/telemetry", True), ("+/telemetry", "A/event", False), ("+/telemetry", "A/telemetry/x", False),
    ("A/plant/#", "A/plant/x/y", True), ("A/plant/#", "A/plant", True), ("A/plant/#", "B/plant/x", False), ("+/+", "A/x", True)])
def test_filters(filter_, topic, fits):
    assert match(filter_, topic) is fits
    assert wait_of({filter_: 7}, topic) == (7 if fits else 0)
