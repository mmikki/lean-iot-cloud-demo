"""The page, in a real browser, as an operator and a releaser use it.
Run by test.sh, in Playwright's container."""

import json
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

# How long it waits for what it expects, unless told otherwise. Other tests and the devices' faults load the computer beside it,
# and a page may make 30 requests: 5 s, the usual, was too little twice.
expect.set_options(timeout=20000)
URL = os.environ["DEMO_URL"]
OPERATORS = json.loads(Path("/run/setup/setup.json").read_text())["operators"]
SHOTS = Path("/shots")
SERIAL = "DEMO-0003"


def sign_in(page, name):
    page.goto(URL)
    page.get_by_label("Name").fill(name)
    page.get_by_label("Password").fill(OPERATORS[name]["password"])
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("heading", name="Devices", level=1)).to_be_visible()


def after_theft(operator) -> None:
    """browser.py stolen: what the page says when one board has the release without the stolen CA (system/drop_ca.py)."""
    operator.get_by_role("link", name="Firmware").click()
    who = operator.locator("[data-stolen]")
    expect(who).to_contain_text("Still trust the stolen CA: ")
    for serial, times in (("FW-0002", 1), ("FW-0003", 1), ("FW-0001", 0)):
        expect(who.locator("p").first.get_by_role("link", name=serial)).to_have_count(times)
    expect(who.locator("p").last.get_by_role("link", name="DEMO-0001")).to_have_count(1)
    expect(operator.locator("tr", has_text="Demo platform CA").filter(has_text="Stolen")).to_have_count(1)
    operator.screenshot(path=SHOTS / "stolen.png", full_page=True)


def hold_them_all(operator, releaser) -> None:
    """browser.py fleet: the whole fleet held, seen on every page, and lifted by another person."""
    hold, sure = (operator.get_by_role("button", name=n) for n in ("Hold the whole fleet", "Yes, hold them all"))
    expect(operator.locator("main")).to_contain_text("It isn't an emergency stop")
    expect(operator.locator("#fleet-banner")).to_be_hidden()
    expect(releaser.get_by_role("button", name="Hold the whole fleet")).to_be_disabled()
    hold.click()
    expect(operator.locator("#toast")).to_contain_text("reason")
    expect(sure).to_be_hidden()
    operator.get_by_label("Reason for the whole fleet").fill("a fault in every device")
    hold.click()
    operator.get_by_role("button", name="Cancel").click()
    expect(sure).to_be_hidden()
    expect(operator.locator("#fleet-banner")).to_be_hidden()
    hold.click()
    sure.click()
    for page in (operator, releaser):
        expect(page.locator("#fleet-banner")).to_contain_text("The whole fleet is held. a fault in every device")
    expect(operator.get_by_role("row", name=re.compile("^DEMO-0001 Held with the fleet"))).to_be_visible()
    expect(operator.get_by_role("button", name="Lift the hold")).to_be_disabled()
    operator.screenshot(path=SHOTS / "fleet_held.png", full_page=True)
    for name in ("Sites", "Batches", "Firmware", "Audit"):
        releaser.get_by_role("link", name=name, exact=True).click()
        expect(releaser.get_by_role("heading", name=name, level=1)).to_be_visible()
        expect(releaser.locator("#fleet-banner")).to_contain_text("a fault in every device")
    releaser.get_by_role("link", name="Lift it").click()
    releaser.get_by_label("Reason for the whole fleet").fill("repaired")
    releaser.get_by_role("button", name="Lift the hold").click()
    for page in (operator, releaser):
        expect(page.locator("#fleet-banner")).to_be_hidden()
    expect(releaser.get_by_role("row", name=re.compile("^DEMO-0001 Released"))).to_be_visible()


def main() -> None:
    wrong = []
    with sync_playwright() as p:
        browser = p.chromium.launch()

        def session(name, **kw):
            page = browser.new_context(viewport={"width": 1100, "height": 1500}, **kw).new_page()
            page.on("pageerror", lambda e: wrong.append(str(e)))
            page.on("console", lambda m: wrong.append(m.text)
                    if m.type == "error" and not re.search("401|409|429", m.text) else None)
            sign_in(page, name)
            return page
        if sys.argv[1:] == ["stolen"]:
            after_theft(session("operator"))
            return ended(wrong)
        if sys.argv[1:] == ["fleet"]:
            hold_them_all(session("operator"), session("releaser"))
            return ended(wrong)
        releaser, operator = session("releaser"), session("operator", color_scheme="dark")

        # The warning is on every page, and leads to production.md (DEMO-2).
        for page in (releaser, operator):
            expect(page.locator("#demo-banner")).to_contain_text("Not for production")
        assert "production" in releaser.request.get(URL + "/production.md").text()

        releaser.get_by_role("link", name=SERIAL).first.click()
        expect(releaser.get_by_role("button", name="Ping")).to_be_disabled()
        expect(releaser.get_by_role("button", name="Hold")).to_be_disabled()
        releaser.get_by_role("button", name="Release").click()
        expect(releaser.locator("#toast")).to_contain_text("reason")
        releaser.get_by_label("Reason").fill("label checked")
        releaser.get_by_role("button", name="Release").click()
        expect(releaser.locator("main")).to_contain_text("Released")

        operator.goto(f"{URL}/#/device/{SERIAL}")
        expect(operator.get_by_role("button", name="Release")).to_be_disabled()
        operator.get_by_role("button", name="Ping").click()
        expect(operator.locator("main")).to_contain_text("answered", timeout=10000)
        domain = operator.locator("[data-domain=telemetry]")
        domain.get_by_text("Change", exact=True).click()
        domain.get_by_role("textbox").fill('{"enabled": true, "interval_s": 1}')
        domain.get_by_role("button", name="Send").click()
        expect(domain.locator("table")).to_contain_text(re.compile(r'"interval_s":1\}.*"interval_s":1\}'), timeout=10000)
        expect(operator.locator(".chart path.line")).to_have_attribute("d", re.compile("L"), timeout=20000)
        operator.locator(".chart svg").hover()
        expect(operator.locator(".chart .tip")).to_contain_text("°C")

        # A change that waits for a device which is away (test_changes.py), and until when to wait for the next.
        operator.goto(f"{URL}/#/device/T-CHANGE-AWAY")
        expect(operator.locator("[data-domain=telemetry]")).to_contain_text(
            re.compile(r"Not on the device yet, since \d.*It goes again until the device takes it"))
        expect(operator.locator("main")).to_contain_text("ended 1 min before it")
        expect(operator.locator("main")).not_to_contain_text("Find out who sends them")
        section = operator.locator("section", has=operator.get_by_role("heading", name="Configuration"))
        section.screenshot(path=SHOTS / "waits.png")
        # One that takes no more for now says so. The page says what that means, beside the problem and beside the change.
        operator.goto(f"{URL}/#/device/T-CHANGE-FULL")
        too_many = re.compile("It takes no more changes for now, as too many came.*Find out who sends them")
        expect(operator.locator("[data-domain=telemetry]")).to_contain_text(too_many)
        told = operator.locator("section", has=operator.get_by_role("heading", name="Health"))
        expect(told).to_contain_text("config waits")
        expect(told).to_contain_text(too_many)
        operator.screenshot(path=SHOTS / "too-many-changes.png")
        operator.goto(f"{URL}/#/device/T-CHANGE-A")
        domain = operator.locator("[data-domain=telemetry]")
        domain.get_by_text("Change", exact=True).click()
        domain.get_by_role("textbox").fill('{"enabled": true, "interval_s": 9}')
        domain.get_by_role("button", name="Send").click()
        expect(operator.locator("#toast")).to_contain_text("Wait ")
        operator.goto(f"{URL}/#/device/{SERIAL}")

        # What it told since it was started, and what another never tells.
        expect(operator.locator("main")).to_contain_text("Round trip to the broker", timeout=90000)
        expect(operator.locator("main")).to_contain_text("last report")

        operator.screenshot(path=SHOTS / "device-dark.png")
        operator.locator("section", has=operator.get_by_role("heading", name="Health")).screenshot(path=SHOTS / "health.png")
        releaser.screenshot(path=SHOTS / "device-light.png")
        releaser.goto(URL + "/#/")
        expect(releaser.get_by_role("heading", name="Devices", level=1)).to_be_visible()
        expect(releaser.locator("tr", has_text="MODEL-0001").last).to_contain_text("Tells nothing")
        releaser.wait_for_timeout(500)
        releaser.screenshot(path=SHOTS / "devices.png")
        # An alarm about an operator, not a device: one that the test made up.
        alarm = {"id": 1, "serial": "*olli", "kind": "operator_limit", "detail": "Too many", "count": 2, "closed_by": None,
                 "opened_at": "2026-12-31T12:00:00Z", "last_at": "2026-12-31T12:00:00Z", "closed_at": None}
        releaser.route("**/api/v1/alarms", lambda route: route.fulfill(json=[alarm, alarm | {"serial": "*", "kind": "quiet"},
                                                                            alarm | {"serial": "SN-1", "kind": "clone"}]))
        alarms = releaser.locator("section", has=releaser.get_by_role("heading", name="Open alarms"))
        expect(alarms.locator("tr", has_text="operator limit")).to_contain_text("Operator olli", timeout=10000)
        expect(alarms.locator("tr", has_text="quiet")).to_contain_text("Many devices")
        expect(alarms.get_by_role("link")).to_have_text(["SN-1"])       # only a device has a page
        releaser.unroute("**/api/v1/alarms")
        # The site: a genuine board waits at its door, and the releaser lets it in.
        releaser.get_by_role("link", name="Sites").click()
        site = releaser.locator("[data-site=site-1]")
        expect(site).to_contain_text("It lets in whom we want", timeout=20000)
        expect(site.locator("tr", has_text="FW-0101")).to_contain_text("By GW-0001")
        expect(site).to_contain_text("Its readings come from its store", timeout=20000)
        expect(site).to_contain_text("% full")
        live = site.get_by_role("button", name="Live for 15 minutes")
        expect(live).to_be_disabled()           # it takes the right to operate
        # Nothing waits there for long, so the page is given what it would say after a cut.
        kept = {"waiting": 1200, "oldest_s": 5400, "delay_ms": None, "used_pct": 7, "set_aside": 0,
                "dropped": {"full": 0, "expired": 0, "too_large": 0}}

        def with_a_store(route):
            answer = route.fetch()
            route.fulfill(response=answer, json=[s | {"store": kept, "apart": 3} for s in answer.json()])
        releaser.route("**/api/v1/sites*", with_a_store)
        expect(site).to_contain_text("1200 readings wait in its store, the oldest for 1 h 30 min · 7 % full", timeout=20000)
        expect(site).to_contain_text("3 readings don't count, and are kept apart")
        releaser.screenshot(path=SHOTS / "store.png")
        releaser.unroute("**/api/v1/sites*")
        expect(site).not_to_contain_text("1200 readings", timeout=20000)
        door = site.locator("tr", has_text="FW-0103").get_by_role("button", name="Add to site-1")
        expect(door).to_be_enabled()
        releaser.screenshot(path=SHOTS / "sites.png")
        door.click()
        expect(releaser.locator("#toast")).to_contain_text("reason")
        releaser.get_by_label("Reason").fill("the label is ours")
        door.click()
        added = site.locator("tr", has_text="FW-0103", has=releaser.get_by_role("button", name="Take away"))
        expect(added).to_contain_text(re.compile("Held.*(asks again|By GW-0001)"), timeout=20000)
        expect(door).to_have_count(0, timeout=20000)
        operator.goto(f"{URL}/#/sites")
        expect(operator.get_by_role("button", name="Take away").first).to_be_disabled()
        operator.goto(f"{URL}/#/device/GW-0001")
        expect(operator.locator("main")).to_contain_text("cuts off every device of its site")
        operator.goto(f"{URL}/#/device/FW-0101")
        expect(operator.locator("main")).to_contain_text("It belongs to site-1")
        # Somebody looks at its readings, once the site knows of it, and then not any more.
        operator.get_by_role("button", name="Live for 15 minutes").click()
        expect(operator.locator("main")).to_contain_text("Live: readings come within a second until", timeout=75000)
        operator.screenshot(path=SHOTS / "live.png")
        operator.goto(f"{URL}/#/sites")
        here = operator.locator("[data-site=site-1]")
        expect(here).to_contain_text("Live: readings come within a second until", timeout=10000)
        here.get_by_role("button", name="End live").click()
        expect(here).to_contain_text("A reading can take a minute to come", timeout=10000)
        releaser.goto(URL + "/#/")
        # Several at once: the operator holds one of the model's kind, and the releaser lets it go again.
        operator.get_by_role("link", name="Batches").click()
        expect(operator.get_by_role("button", name="Start")).to_be_enabled()
        operator.get_by_label("DEMO-0003").check()
        operator.get_by_role("button", name="Start").click()
        expect(operator.locator("#toast")).to_contain_text("reason")
        operator.get_by_label("Reason").fill("a batch of one")
        operator.get_by_role("button", name="Start").click()
        batch = operator.locator("[data-batch]", has_text="a batch of one")
        expect(batch).to_contain_text("1 of 1 done", timeout=10000)
        operator.screenshot(path=SHOTS / "batches.png")
        releaser.get_by_role("link", name="Batches").click()
        releaser.get_by_label("DEMO-0003").check()
        releaser.get_by_label("Reason").fill("back to work")
        releaser.get_by_role("button", name="Start").click()
        expect(releaser.locator("[data-batch]", has_text="back to work")).to_contain_text("1 of 1 done", timeout=10000)
        releaser.goto(URL + "/#/")
        maintainer = session("maintainer")
        maintainer.get_by_role("link", name="FW-0001").first.click()
        expect(maintainer.get_by_role("button", name="Restart")).to_be_enabled()
        maintainer.get_by_label("New version").select_option("1.3.0")
        maintainer.get_by_role("button", name="Update").click()
        expect(maintainer.locator("#toast")).to_contain_text("out for good")
        maintainer.get_by_role("checkbox").check()
        maintainer.get_by_role("button", name="Update").click()
        expect(maintainer.get_by_role("button", name="Restart")).to_be_disabled()
        expect(maintainer.locator("main")).to_contain_text("It runs 1.3.0", timeout=90000)
        expect(maintainer.locator("tr", has_text="Update to 1.3.0")).to_contain_text("Installed", timeout=30000)
        maintainer.screenshot(path=SHOTS / "update.png")
        # And the same from the page for more devices: FW-0003 is the one left.
        maintainer.get_by_role("link", name="Firmware").click()
        maintainer.get_by_label("Version").select_option("1.2.0")
        maintainer.get_by_label("FW-0003").check()
        expect(maintainer.get_by_label("Minutes to wait after them")).to_have_value("10")
        maintainer.get_by_role("button", name="Start").click()
        rollout = maintainer.locator("[data-rollout]").first
        expect(rollout).to_contain_text("FW-0003 went back", timeout=90000)
        maintainer.screenshot(path=SHOTS / "rollouts.png")
        rollout.get_by_role("button", name="End").click()
        expect(rollout).to_contain_text("ended by maintainer")
        maintainer.get_by_role("link", name="Devices").click()
        expect(maintainer.locator("tr", has_text="Restarted, as ordered or by hand").first).to_be_visible()
        releaser.get_by_role("link", name="Firmware").click()
        expect(releaser.locator("main")).to_contain_text("1.3.0")
        expect(releaser.locator("tr", has_text="1.3.0")).to_contain_text("Shut out for good")
        expect(releaser.locator("tr", has_text="1.1.0")).to_contain_text("Stay as a rescue")
        expect(releaser.locator("tr", has_text="Demo platform CA 2")).to_contain_text("The cloud")
        releaser.screenshot(path=SHOTS / "firmware.png", full_page=True)
        releaser.get_by_role("link", name="Audit").click()
        expect(releaser.locator("main")).to_contain_text("release done")
        releaser.get_by_role("button", name="Sign out").click()
        expect(releaser.get_by_role("heading", name="Sign in")).to_be_visible()
        browser.close()
    ended(wrong)


def ended(wrong) -> None:
    if wrong:
        sys.exit("The browser's errors:\n" + "\n".join(wrong))
    print("browser: passed")


main()
