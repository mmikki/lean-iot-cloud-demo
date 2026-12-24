"""The device: its storage, its reports, local edits with a licence, and
changes from the cloud, each for the state it expects: the two writers'
counters, n and e."""

from __future__ import annotations

import copy

import dcbor
from recon import BLOCK, EMPTY, SCHEMAS, V, Limits, convert, h


class Device:
    # Domains whose content from the cloud is on trial until a connection
    # with it is answered (step 19, api-design.md, section 30): the client's
    # mqtt, whose keep-alive can keep the device from being answered.
    TRIAL = ("mqtt",)

    def __init__(self, serial: str, firmware: dict[str, int], verifier=None, limits: Limits = Limits()):
        """verifier: the integrator's licence verifier (the draft, 2.8),
        none for a device without local edits; limits: the integrator's
        choices, set at build time (2.11)."""
        if limits.local_edits and verifier is None:
            raise ValueError("local edits need a licence verifier")
        self.serial = serial
        self.firmware = dict(firmware)       # domain -> schema version
        self.verifier = verifier
        self.limits = limits
        self.online = False
        self.out: list[tuple[str, dict]] = []   # (the topic's message type, the payload)
        # The reports the cloud hasn't acknowledged: for each domain, the
        # number of the last report that carried it, and a full report's.
        # No copies: a resend carries what the domains have now (the draft,
        # 2.3). In RAM only, as a restart's full report replaces them.
        self.sent: dict[str, int] = {}
        self.full = 0
        self.count = 0   # the reports in this block, in RAM
        # What survives a restart (the draft, 2.3): each domain's schema,
        # content and counts, the audit queue and its counters. No base: the
        # cloud knows it from n, the change it sent or the factory's record.
        self.flash = {"domains": {}, "audit": [], "next_seq": 1, "lost": 0, "edits": 0, "report_block": 1,
                      "trusted_time": 0, "overwrote": []}

    # --- Manufacture -----------------------------------------------------

    def manufacture(self, profile: dict[str, bytes] | None) -> None:
        """The factory writes a profile, or some of it, or nothing: a domain
        left out is the empty domain (the draft, 2.4)."""
        profile = profile or {}
        assert len(self.firmware) <= self.limits.domains
        for domain, version in self.firmware.items():
            content = profile.get(domain, EMPTY)
            self._check(domain, version, content)
            self.flash["domains"][domain] = {"schema": version, "content": content, "n": 0, "e": 0}

    # --- Reports -----------------------------------------------------------

    def entry(self, domain: str) -> dict:
        d = self.flash["domains"][domain]
        # n: the last change from the cloud applied; e: local edits since.
        e = {"schema": d["schema"], "content": h(d["content"]), "n": d["n"], "e": d["e"]}
        if "from" in d:
            e["from"] = d["from"]
        if "rejected" in d:
            e["rejected"] = d["rejected"]   # a change taken back: until the next one is applied
        return e

    def connect(self) -> None:
        """The registration first, with the limits in its config section
        (the simple model's, which the simulation doesn't model: it is
        taken as delivered); then the full report."""
        self.online = True
        self.out.append(("register", {"config": self.limits.announce()}))
        self._state(list(self.flash["domains"]), full=True)
        self._send_audit()

    def disconnect(self) -> None:
        self.online = False

    def restart(self) -> None:
        """RAM is lost; a new block of report numbers, the start's one
        write to storage."""
        self.online = False
        self.out.clear()
        self.sent.clear()
        self.full = 0
        self.flash["report_block"] += 1
        self.count = 0

    def _report(self, domain: str, **extra) -> None:
        self._state([domain], **extra)

    def _state(self, domains: list[str], full: bool = False, **extra) -> None:
        """A report of these domains as they are now, numbered anew. Each
        domain waits for this report's acknowledgement, and a newer report
        of it replaces this one."""
        if not self.online:
            return
        seq = self._next_report()
        msg = {"seq": seq, "domains": {d: self.entry(d) for d in domains}, **extra}
        if full:
            msg["full"] = True
            self.full = seq
        for d in domains:
            self.sent[d] = seq
        self._send("state", msg)

    @property
    def unacked(self) -> dict:
        """The reports waiting for an acknowledgement: each domain's
        latest, and a full report's."""
        return {seq: None for seq in {*self.sent.values(), self.full} if seq}

    def resend(self) -> bool:
        """The resend timer: what the domains whose reports wait for an
        acknowledgement have now, in a new report, and the audit events.
        The cloud acknowledges a report only once it has stored it (the
        simple model's registration, 3)."""
        if not self.online:
            return False
        if self.full:
            self._state(list(self.flash["domains"]), full=True)
        elif self.sent:
            self._state([d for d in self.flash["domains"] if d in self.sent])
        if self.flash["audit"]:
            # Events not yet acknowledged; the count of lost ones rides with
            # them, and grows only when an event is added.
            self._send_audit()
        return bool(self.out)

    def _next_report(self) -> int:
        """Each report's number, rising across restarts, so the cloud can
        tell a late copy of an old report from a new one: the block from
        storage, the count in RAM."""
        self.count += 1
        if self.count == BLOCK:
            self.flash["report_block"] += 1   # the count ran out: a new block
            self.count = 1
        return self.flash["report_block"] * BLOCK + self.count

    def _send(self, kind: str, msg: dict) -> None:
        self.out.append((kind, {"v": V, **msg}))

    def _send_audit(self) -> None:
        """The oldest events that fit one packet, with the count of those
        lost; the next ones once these are acknowledged, so the cloud gets
        them in order (the draft, 2.3)."""
        if not (self.online and (self.flash["audit"] or self.flash["lost"])):
            return
        msg = {"v": V, "events": [], "lost": self.flash["lost"]}
        for event in self.flash["audit"]:
            msg["events"].append(event)
            if len(dcbor.encode(msg)) > self.limits.max_packet and len(msg["events"]) > 1:
                msg["events"].pop()
                break
        self._send("audit", {"events": copy.deepcopy(msg["events"]), "lost": msg["lost"]})

    # --- From the cloud ------------------------------------------------------

    def receive(self, kind: str, msg: dict) -> None:
        """A message from the cloud: its type is the topic's, the payload
        has the rest."""
        if msg.get("v") != V:
            return   # a protocol this firmware doesn't know
        if kind == "fetch":
            d = self.flash["domains"].get(msg["domain"])
            if d is not None and h(d["content"]) == msg["hash"]:
                self._send("content", {"domain": msg["domain"], "schema": d["schema"], "content": d["content"]})
            elif d is not None:
                # The cloud's view is old: a newer report of this domain was
                # lost. Its current state answers, numbered and acknowledged.
                self._report(msg["domain"])
        elif kind == "change":
            self._change(msg)
        elif kind == "state/ack":
            # Only a domain's latest report clears it: an older one's
            # acknowledgement says nothing of what it has now.
            self.sent = {d: seq for d, seq in self.sent.items() if seq != msg["seq"]}
            if self.full == msg["seq"]:
                self.full = 0
        elif kind == "audit/ack":
            before = len(self.flash["audit"])
            self.flash["audit"] = [e for e in self.flash["audit"] if e["seq"] > msg["seq"]]
            if self.flash["audit"] and len(self.flash["audit"]) < before:
                self._send_audit()   # the next batch
        else:
            raise ValueError(kind)

    def _change(self, msg: dict) -> None:
        """A change, identified by its domain and its number n. The report
        that follows is its answer: the state shows it applied (n), refused
        for a state the cloud didn't know of (the counts), or for a schema
        the device has left. Only a change refused for itself, a content
        not valid in its schema or a rebase that isn't the device's
        content, needs saying: "rejected", with its number."""
        domain = msg["domain"]
        d = self.flash["domains"].get(domain)
        if d is None:
            return
        if d["n"] == msg["n"]:
            self._report(domain)   # a resent copy of a change applied: answered again
            return
        # The state the change was made for, by the two writers' counts: a
        # content can come back to earlier bytes (ABA), a count can't. The
        # device never decides (2.5).
        if msg["schema"] != d["schema"] or [d["n"], d["e"]] != msg["expect"]:
            self._report(domain)
            return
        if "rebase" in msg:
            # Adopting the device's own content: only its hash comes, and
            # it must be what the device has (the draft, 2.6).
            if msg["rebase"] != h(d["content"]):
                self._report(domain, rejected=msg["n"])
                return
            new = d["content"]
        else:
            new = msg["content"]
            try:
                self._check(domain, d["schema"], new)
            except ValueError:
                self._report(domain, rejected=msg["n"])
                return
        if d["e"] > 0 and "rebase" not in msg:
            # Local edits overwritten: allowed only by an agent's decision,
            # which the invariants look for.
            self.flash["overwrote"].append((domain, h(d["content"])))
        if domain in self.TRIAL and "trial" not in d and "rebase" not in msg:
            # On trial: what it had, kept beside it, in the same record. A
            # second change on trial keeps the first's: the content that passed.
            d["trial"] = {"content": d["content"], "n": d["n"], "e": d["e"]}
        d["content"] = new
        d["n"] = msg["n"]   # the newest change applied: the cloud knows its content
        d["e"] = 0
        d.pop("from", None)
        d.pop("rejected", None)   # a newer change: the cloud has decided again
        self._report(domain)

    # --- The fallback (step 19) ------------------------------------------------

    def answered(self) -> None:
        """A connection's registration answered, stored or hold: the device
        can be reached, so the content on trial passes."""
        for d in self.flash["domains"].values():
            d.pop("trial", None)

    def fall_back(self, domain: str) -> str:
        """After so many attempts with this domain's content that the
        registration didn't answer: back to what passed, or, from content
        that had passed, to the initial content at n 0, as a new device has
        it. Either way a change from the cloud is taken back, and every
        report of the domain says which, until the next change is applied.
        Content of the device's own (n 0, or local edits) isn't the cloud's
        to take back: "none"."""
        d = self.flash["domains"][domain]
        if "trial" in d:
            rejected, before = d["n"], d.pop("trial")
            d.update(before)
            level = "before"
        elif d["n"] > 0 and d["e"] == 0:
            rejected = d["n"]
            d.update({"content": EMPTY, "n": 0, "e": 0})
            level = "initial"
        else:
            return "none"
        d["rejected"] = rejected
        d.pop("from", None)
        self._report(domain)   # offline, the next full report says it
        return level

    # --- Local edits (the draft, 2.8) ------------------------------------------

    def local_edit(self, domain: str, content: bytes, licence: bytes, now: int, reason: int | None = None) -> str:
        """reason: the technician's tool's code, passed through, never read
        (the draft, 2.11)."""
        if not self.limits.local_edits:
            return "not allowed"   # a device without local edits never drifts
        if now < self.flash["trusted_time"]:
            return "clock"   # the clock went back past the last time trusted
        d = self.flash["domains"].get(domain)
        if d is None:
            return "domain"
        licence_id, why = self.verifier(licence, self.serial, domain, now)
        if licence_id is None:
            return why
        if len(licence_id.encode()) > self.limits.licence_id_bytes:
            return "licence id"
        try:
            self._check(domain, d["schema"], content)
        except ValueError:
            return "invalid"
        self.flash["trusted_time"] = now
        d.pop("trial", None)   # the technician's content: on site, not the cloud's to take back
        before = h(d["content"])
        d["content"] = content
        d["e"] += 1   # drift, even if back at the base's bytes
        d.pop("from", None)
        self.flash["edits"] += 1
        # n and e say which edit this is, on which change: the first edit on
        # change n (e = 1) has the base as its content before, which the
        # cloud checks against its own record of n.
        event = {"seq": self.flash["next_seq"], "domain": domain, "schema": d["schema"], "n": d["n"], "e": d["e"],
                 "before": before, "after": h(content), "at": now, "licence": licence_id}
        if reason is not None and self.limits.reasons:
            event["reason"] = reason
        self.flash["next_seq"] += 1
        self._report(domain)
        if self.limits.audit_events == 0:
            return "ok"   # no audit queue: e still counts the edit
        if len(self.flash["audit"]) >= self.limits.audit_events:
            self.flash["audit"].pop(0)
            self.flash["lost"] += 1
        self.flash["audit"].append(event)
        if len(self.flash["audit"]) == 1:
            self._send_audit()   # else a batch is on its way, and its ack sends the rest
        return "ok"

    # --- Firmware updates (the draft, 2.7) ----------------------------------------

    def firmware_update(self, firmware: dict[str, int]) -> None:
        for domain, new in firmware.items():
            d = self.flash["domains"].get(domain)
            if d is None:
                assert len(self.flash["domains"]) < self.limits.domains
                self.flash["domains"][domain] = {"schema": new, "content": EMPTY, "n": 0, "e": 0}
                continue
            old = d["schema"]
            if new == old:
                continue
            # The counts stay: the cloud converts its record of change n, as
            # the device converted the content, and with "from" it can
            # convert what it has of the content too.
            prior = {"schema": old, "content": h(d["content"])}
            d["content"] = convert(domain, d["content"], old, new)
            d["schema"] = new
            d["from"] = prior
            d.pop("trial", None)   # what it had is in the old schema: the new firmware's content stands
        self.firmware = dict(firmware)

    # --- Helpers ------------------------------------------------------------------

    def _check(self, domain: str, version: int, content: bytes) -> None:
        if len(content) > self.limits.domain_bytes:
            raise ValueError("larger than a domain may be")
        value = dcbor.decode(content)   # raises NotDeterministic, a ValueError
        if not SCHEMAS[(domain, version)].valid(value):
            raise ValueError("not valid in its schema")
