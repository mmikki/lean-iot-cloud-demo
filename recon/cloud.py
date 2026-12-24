"""The cloud: contents by (domain, schema, hash), each device's view and
desired configuration, its records of each domain's base, drift and
conflicts, the audit trail, and the configuration management agent's
decisions."""

from __future__ import annotations

from dataclasses import dataclass, field

import dcbor
from recon import EMPTY, V, convert, h

# A domain's status in the cloud's view:
OK = "ok"                    # content is its base: the device has what it was given
DRIFTED = "drifted"          # local edits on the base (the draft, 2.6)
CONFLICT = "conflict"        # a change met local edits (2.5)
UNKNOWN_BASE = "unknown_base"    # no record of the base, or a record the device contradicts (2.7)
REJECTED = "rejected"        # the device rejected a change for itself: the cloud sent a bad one
FETCHING = "fetching"        # content the cloud doesn't have yet, asked for
PENDING = "pending"          # a change sent, not yet answered
OVER_LIMIT = "over_limit"    # the desired content is larger than the device announced it takes

NEEDS_AGENT = {DRIFTED, CONFLICT, UNKNOWN_BASE, REJECTED, OVER_LIMIT}
HELD = {CONFLICT, REJECTED}  # until the agent resolves it


@dataclass
class Record:
    serial: str
    product: str
    view: dict = field(default_factory=dict)       # domain -> the device's last report
    status: dict = field(default_factory=dict)     # domain -> a status above
    desired: dict = field(default_factory=dict)    # domain -> (schema, content)
    pending: dict = field(default_factory=dict)    # domain -> the change sent: n, expect, the message
    seq: dict = field(default_factory=dict)        # domain -> the newest report applied
    n: dict = field(default_factory=dict)          # domain -> the last change's number
    # The bases: domain -> {n: (schema, hash)}, the factory's record as 0
    # and each change sent; the device reports only n. Kept from the n the
    # device last reported, and the factory's always: a device that lost
    # its storage is back at it (the draft, 2.1).
    bases: dict = field(default_factory=dict)
    contradicted: dict = field(default_factory=dict)   # domain -> the n whose record the audit contradicted
    taken_back: dict = field(default_factory=dict)  # domain -> the change the device took back, once seen
    audit: dict = field(default_factory=dict)      # seq -> event
    lost: int = 0
    limits: dict | None = None   # the registration's config section (the draft, 2.11), once connected
    # The device's storage's life (the draft, 2.3): the numbers above are
    # its. A device without one has one life.
    life: int | None = None
    lives: set = field(default_factory=set)        # every life seen: a late copy of an old one changes nothing
    past_audit: list = field(default_factory=list)  # the audits of lives before, with what they lost


class Cloud:
    def __init__(self):
        self.contents: dict[tuple[str, int, bytes], bytes] = {}
        self.profiles: dict[tuple[str, str], dict[str, tuple[int, bytes]]] = {}
        self.devices: dict[str, Record] = {}
        self.decisions: list[dict] = []
        self.out: list[tuple[str, str, dict]] = []   # (serial, the topic's message type, the payload)
        self.stale = 0   # late copies of older reports, ignored

    # --- Contents and profiles -------------------------------------------------

    def store(self, content: bytes, domain: str, schema: int) -> bytes:
        key = h(content)
        self.contents[(domain, schema, key)] = content
        return key

    def content(self, domain: str, schema: int, key: bytes) -> bytes | None:
        if key == h(EMPTY):
            return EMPTY
        return self.contents.get((domain, schema, key))

    def add_profile(self, product: str, name: str, values: dict[str, tuple[int, dict]]) -> dict[str, bytes]:
        encoded = {}
        for domain, (schema, value) in values.items():
            content = dcbor.encode(value)
            self.store(content, domain, schema)
            encoded[domain] = content
        self.profiles[(product, name)] = {d: (values[d][0], encoded[d]) for d in values}
        return encoded

    def manufactured(self, serial: str, product: str, profile: str | None,
                     written: dict[str, tuple[int, bytes]], own: tuple[str, ...] = ()) -> None:
        """The factory tells the cloud about a device: the profile it
        should have, and what it wrote into each domain, of the profile or
        the device's own, such as a calibration, which the device should
        keep. What it wrote is each domain's base at n = 0; a domain it
        doesn't list was left empty."""
        rec = self.devices.setdefault(serial, Record(serial, product))
        if profile is not None:
            rec.desired = dict(self.profiles[(product, profile)])
        for domain, (schema, content) in written.items():
            rec.bases[domain] = {0: (schema, self.store(content, domain, schema))}
            if domain in own:
                rec.desired[domain] = (schema, content)

    def registered(self, serial: str, config: dict) -> None:
        """The device's limits, from its registration at each connection:
        the cloud checks a change against them before it sends it."""
        self.devices[serial].limits = dict(config)

    def fits(self, rec: Record, content: bytes) -> bool:
        return rec.limits is None or len(content) <= rec.limits["domain_bytes"]

    def desire(self, serial: str, domain: str, schema: int, value: dict) -> None:
        """An operator's or a pipeline's change: what the device should
        have. Sent when the device's view allows it; refused at once if the
        device announced it can't take it."""
        content = dcbor.encode(value)
        if not self.fits(self.devices[serial], content):
            raise ValueError(f"{len(content)} B, larger than {serial} takes in a domain")
        self.store(content, domain, schema)
        self.devices[serial].desired[domain] = (schema, content)
        self._reconcile(self.devices[serial], domain)

    # --- The base, from the records ---------------------------------------------

    def base(self, rec: Record, domain: str, schema: int, n: int) -> bytes | None:
        """The hash of the content change n delivered, in the given schema,
        converting the record if a firmware update moved the domain since;
        None without a record. A domain the cloud never had a record of
        was left empty by the factory: its base at n = 0 is the empty
        domain. (Records it no longer keeps are not that.)"""
        if domain not in rec.bases:
            return h(EMPTY) if n == 0 else None
        record = rec.bases[domain].get(n)
        if record is None:
            return None
        bschema, key = record
        if bschema == schema:
            return key
        content = self.content(domain, bschema, key)
        if content is None:
            return None
        return self.store(convert(domain, content, bschema, schema), domain, schema)

    # --- From devices ----------------------------------------------------------

    def receive(self, serial: str, kind: str, msg: dict) -> None:
        """A message from a device: its type is the topic's, the payload
        has the rest. The serial is the topic's, which the broker's policy
        checked."""
        if msg.get("v") != V:
            return   # a protocol the cloud doesn't know: not acknowledged
        rec = self.devices[serial]
        life = msg.get("life")
        if kind in ("state", "audit") and life != rec.life:
            if life in rec.lives:
                return   # a late copy from a life before: its device is gone, nothing to acknowledge
            # A new life: the device's storage is new, or was lost. Its
            # numbers start again; what it had is in its full report.
            rec.lives.add(life)
            rec.life = life
            rec.seq = {}
            if rec.audit or rec.lost:
                rec.past_audit.append((rec.audit, rec.lost))
            rec.audit, rec.lost = {}, 0
        acked = {"life": life} if life is not None else {}
        if kind == "state":
            # 1. received; 2. recorded, with what it leads to; 3. the write
            # succeeded (the simulation drops a message whose write fails,
            # before this); 4. then acknowledged. A report already recorded,
            # or older than one, is acknowledged too: the device resends
            # until it has the acknowledgement. What the report leads to,
            # such as a fetch or a change, follows the acknowledgement.
            first = len(self.out)
            for domain, entry in msg["domains"].items():
                self._state(rec, domain, entry, msg["seq"], msg.get("full", False), msg.get("rejected"))
            self.out.insert(first, (serial, "state/ack", {"v": V, "seq": msg["seq"], **acked}))
        elif kind == "content":
            domain = msg["domain"]
            self.store(msg["content"], domain, msg["schema"])
            self._classify(rec, domain)
        elif kind == "audit":
            for e in msg["events"]:
                rec.audit[e["seq"]] = e
                self._check_event(rec, e)
            rec.lost = max(rec.lost, msg["lost"])
            self._send(serial, "audit/ack", {"seq": max(rec.audit), **acked})
        else:
            raise ValueError(kind)

    def _check_event(self, rec: Record, e: dict) -> None:
        """The first edit on change n (e = 1) had the base as its content
        before: if the cloud's record of n says otherwise, the record is
        wrong, and the agent must know."""
        if e["e"] != 1:
            return
        base = self.base(rec, e["domain"], e["schema"], e["n"])
        if base is None or base == e["before"]:
            return   # no record left to check, or it agrees
        rec.contradicted[e["domain"]] = e["n"]
        if e["domain"] in rec.view and rec.status.get(e["domain"]) not in HELD:
            self._classify(rec, e["domain"])

    def _state(self, rec: Record, domain: str, entry: dict, seq: int, full: bool, rejected: int | None) -> None:
        """Judged by the state, not by the change's answer, which may be
        lost: what the device has says whether a change was applied."""
        if seq <= rec.seq.get(domain, 0):
            self.stale += 1
            return   # a late copy of an older report
        rec.seq[domain] = seq
        if "from" in entry and domain in rec.view:
            self._converted(rec, domain, entry)
        rec.view[domain] = entry
        # The records older than the device's n can't be its base again.
        if domain in rec.bases:
            rec.bases[domain] = {k: v for k, v in rec.bases[domain].items() if k >= entry["n"] or k == 0}
        if rec.contradicted.get(domain, entry["n"]) != entry["n"]:
            del rec.contradicted[domain]   # a newer change applied: a base the cloud sent
        back = entry.get("rejected")
        if back is not None and rec.taken_back.get(domain) != back:
            # A change the device applied, couldn't keep, and took back (step
            # 19): rejected as one refused for itself. Never sent again by
            # itself, or the device would fall back again; the agent decides.
            rec.taken_back[domain] = back
            rec.pending.pop(domain, None)
            rec.desired.pop(domain, None)
            rec.status[domain] = REJECTED
            return
        sent = rec.pending.get(domain)
        if sent is not None:
            if rejected == sent["n"]:
                # Refused for itself: invalid in its schema, or a rebase that
                # isn't the device's content. Never sent again; the agent decides.
                del rec.pending[domain]
                rec.desired.pop(domain, None)
                rec.status[domain] = REJECTED
                return
            # Still on its way: the state it was made for, in its schema. A
            # domain converted to another schema since can't take it.
            counts = [entry["n"], entry["e"]] == sent["expect"]
            waiting = counts and entry["schema"] == sent["msg"]["schema"]
            if entry["n"] == sent["n"]:
                del rec.pending[domain]                      # applied
            elif waiting and not full:
                return                                       # not yet: still on its way
            else:
                # Lost, refused for a state the cloud saw too late, or the
                # schema moved: decided again from this state. Over local
                # edits, the change met a technician's: a conflict.
                del rec.pending[domain]
                if not counts and entry["e"] > 0:
                    rec.status[domain] = CONFLICT
                    return
        if rec.status.get(domain) in HELD:
            return
        self._classify(rec, domain)

    def _converted(self, rec: Record, domain: str, entry: dict) -> None:
        """The device converted a domain in a firmware update: the cloud
        makes the same conversion of what it has (the draft, 2.7). Its
        record of the base it converts when it needs it."""
        old, new = entry["from"]["schema"], entry["schema"]
        before = self.content(domain, old, entry["from"]["content"])
        if before is not None:
            self.store(convert(domain, before, old, new), domain, new)
        if domain in rec.desired and rec.desired[domain][0] == old:
            after = convert(domain, rec.desired[domain][1], old, new)
            self.store(after, domain, new)
            rec.desired[domain] = (new, after)

    def _classify(self, rec: Record, domain: str) -> None:
        entry = rec.view[domain]
        if domain in rec.pending:
            return
        if self.content(domain, entry["schema"], entry["content"]) is None:
            rec.status[domain] = FETCHING
            self._send(rec.serial, "fetch", {"domain": domain, "hash": entry["content"]})
            return
        base = self.base(rec, domain, entry["schema"], entry["n"])
        if (base is None                                          # no record of the base
                or (entry["e"] == 0 and base != entry["content"])  # no edits, yet not the base
                or rec.contradicted.get(domain) == entry["n"]):     # the audit says otherwise
            rec.status[domain] = UNKNOWN_BASE
        elif entry["e"] > 0:
            rec.status[domain] = DRIFTED     # local edits, even back at the base's bytes
        else:
            rec.status[domain] = OK
            self._reconcile(rec, domain)

    def _reconcile(self, rec: Record, domain: str) -> None:
        """Send the desired content to a domain in step with its base."""
        if rec.status.get(domain) != OK or domain not in rec.desired or domain not in rec.view:
            return
        schema, content = rec.desired[domain]
        entry = rec.view[domain]
        if schema != entry["schema"] or h(content) == entry["content"]:
            return
        if not self.fits(rec, content):
            rec.status[domain] = OVER_LIMIT   # desired before the limits were known
            return
        self._change(rec, domain, content)

    def _change(self, rec: Record, domain: str, content: bytes, rebase: bool = False) -> None:
        """A change, numbered by n in its domain; or with rebase, the
        device's own content adopted: its hash in place of its bytes, which
        the device has. Recorded as the base of n."""
        if not rebase and not self.fits(rec, content):
            raise ValueError("larger than the device takes in a domain")
        entry = rec.view[domain]
        n = rec.n[domain] = max(rec.n.get(domain, 0), entry["n"]) + 1
        expect = [entry["n"], entry["e"]]
        body = {"rebase": h(content)} if rebase else {"content": content}
        msg = {"v": V, "domain": domain, "schema": entry["schema"], "n": n, "expect": expect, **body}
        # A domain without records was left empty by the factory: its base
        # at n = 0 is made explicit before the first change is recorded.
        rec.bases.setdefault(domain, {0: (entry["schema"], h(EMPTY))})[n] = \
            (entry["schema"], self.store(content, domain, entry["schema"]))
        rec.pending[domain] = {"n": n, "expect": expect, "msg": msg}
        rec.status[domain] = PENDING
        self.out.append((rec.serial, "change", msg))

    def resend(self, serial: str) -> bool:
        """The resend timer, for a connected device: a change not yet
        answered by a report, as it was sent, and a fetch not yet answered.
        Both go at QoS 0; the device's next report is their answer."""
        rec = self.devices[serial]
        sent = False
        for pending in rec.pending.values():
            self.out.append((serial, "change", pending["msg"]))
            sent = True
        for domain, status in rec.status.items():
            if status == FETCHING:
                self._send(serial, "fetch", {"domain": domain, "hash": rec.view[domain]["content"]})
                sent = True
        return sent

    def _send(self, serial: str, kind: str, msg: dict) -> None:
        self.out.append((serial, kind, {"v": V, **msg}))

    # --- The agent's decisions (the draft, 2.6) ------------------------------------

    def resolve(self, serial: str, domain: str, how: str, value: dict | None = None, by: str = "agent") -> None:
        """adopt: the device's content becomes the managed version.
        revert: the local edits are discarded, and the device gets what the
        cloud wants now: its desired version, the base only if nothing was
        desired since (phase 3). replace: a new version."""
        rec = self.devices[serial]
        entry = rec.view[domain]
        schema = entry["schema"]
        local = self.content(domain, schema, entry["content"])
        if how == "adopt":
            if local is None:
                raise ValueError("adopt needs the device's content")
            content = local
        elif how == "revert" and rec.desired.get(domain, (None,))[0] == schema:
            content = rec.desired[domain][1]
        elif how == "revert":
            base = self.base(rec, domain, schema, entry["n"])
            if base is None or rec.contradicted.get(domain) == entry["n"]:
                raise ValueError("revert needs the base")
            content = self.content(domain, schema, base)
        elif how == "replace":
            content = dcbor.encode(value)
            self.store(content, domain, schema)
        else:
            raise ValueError(how)
        self.decisions.append({"serial": serial, "domain": domain, "how": how, "by": by,
                               "overrides": entry["content"]})
        rec.desired[domain] = (schema, content)
        self._change(rec, domain, content, rebase=how == "adopt")

    # --- Views for the tests -----------------------------------------------------

    def needing_agent(self) -> list[tuple[str, str, str]]:
        return [(r.serial, d, s) for r in self.devices.values() for d, s in r.status.items() if s in NEEDS_AGENT]
