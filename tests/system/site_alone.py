"""The site when a part of it is gone (docs/site.md, section 9): test.sh stops the parts, and runs these between."""

import time

import pytest
from at_site import GATEWAY, LISTED_S, REFUSED, TAKEN, AtSite, gateway_is_released, on_the_list, seen
from conftest import until

HELD, FREE, NOBODY = "T-ALONE-1", "T-ALONE-2", "T-ALONE-3"
BOARD = "FW-0102"


@pytest.mark.before
def test_two_devices_of_the_site(cloud):
    gateway_is_released(cloud)
    for serial, access in ((HELD, "limited"), (FREE, "released")):
        cloud.db.execute("INSERT INTO platform.device (serial, expected, site, access) VALUES (%s, true, 'site-1', %s)",
                         (serial, access))
    until(lambda: on_the_list(cloud, HELD) and on_the_list(cloud, FREE), timeout=LISTED_S)


@pytest.mark.alone
def test_the_site_goes_on_with_its_last_list():
    """The gateway is stopped and has lost its storage, and the site's broker has just started: nobody else can answer here."""
    with AtSite(FREE) as free, AtSite(HELD) as held, AtSite(NOBODY) as nobody:
        until(lambda: free.says(f"d2c/{FREE}/telemetry") == TAKEN, timeout=30)
        assert held.says(f"d2c/{HELD}/register") == TAKEN and held.says(f"d2c/{HELD}/telemetry") == REFUSED
        assert nobody.says(f"d2c/{NOBODY}/register") == REFUSED


@pytest.mark.back
def test_the_gateway_gets_its_list_again(cloud):
    """Until then it has the empty one, which it doesn't pass on."""
    until(lambda: seen(cloud, GATEWAY)["online"] and on_the_list(cloud, HELD), timeout=60)
    with AtSite(HELD) as held:
        assert held.says(f"d2c/{HELD}/register") == TAKEN
    for serial in (HELD, FREE):
        cloud.db.execute("UPDATE platform.device SET site = NULL WHERE serial = %s", (serial,))
    until(lambda: on_the_list(cloud, HELD) is False and on_the_list(cloud, FREE) is False, timeout=LISTED_S)
    # Its boards came back too, and the one that the releaser has let in since, by the page: tests/browser.py.
    until(lambda: (r := seen(cloud, "FW-0103"))["registration"] and (r["via"], r["access"]) == (GATEWAY, "limited"), timeout=60)
    # One of them is held, as the next test needs it.
    assert cloud.change(BOARD, "hold") == ("done", None)
    until(lambda: seen(cloud, BOARD)["registration"]["answer"] == "hold", timeout=60)


@pytest.mark.no_program
def test_a_release_waits_for_the_sites_program(cloud):
    """It is stopped, so the site's broker doesn't know of the release. The board would lose its first readings."""
    cloud.released(BOARD)
    until(lambda: (d := cloud.domain(GATEWAY, "site"))["content"]["devices"][BOARD] == {"released": True} and d["status"] == "ok",
          timeout=LISTED_S)
    time.sleep(4)       # the board asks again every 2 to 4 seconds at first
    assert seen(cloud, BOARD)["registration"]["answer"] == "hold"


@pytest.mark.program
def test_and_is_told_once_that_has_done_its_work(cloud):
    until(lambda: seen(cloud, BOARD)["registration"]["answer"] == "stored", timeout=30)
    n = cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s", BOARD)
    until(lambda: cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s", BOARD) > n, timeout=30)
