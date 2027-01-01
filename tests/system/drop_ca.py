"""After the theft of the platform CA's key (second_ca.py) a signed release takes that CA out of the boards. test.sh makes
1.4.0, runs this, and then false_cloud.py."""

import pytest
from conftest import CA, SECOND_CA, authority, until
from cryptography.hazmat.primitives import hashes

UPDATED, LEFT, AT_THE_SITE = "FW-0001", "FW-0003", "FW-0102"


def fingerprint(where, name="platform"):
    return authority(name, where)[1].fingerprint(hashes.SHA256()).hex()


def groups(cloud, sha256):
    """Who trusts this CA, who doesn't, and who can't tell."""
    got, after = {}, ""
    while page := cloud.operator("GET", f"/cas/{sha256}/devices?limit=200&after={after}")[1]:
        for d in page:
            got.setdefault(d["trusts"], set()).add(d["serial"])
        after = page[-1]["serial"]
    counted = next(c for c in cloud.operator("GET", "/cas")[1] if c["sha256"] == sha256)["devices"]
    assert counted == {k: len(got.get(k, ())) for k in ("yes", "no", "unknown")}
    return got


@pytest.mark.before
def test_the_cloud_knows_who_still_trusts_the_stolen_ca(cloud):
    cas = {c["sha256"]: c for c in cloud.operator("GET", "/cas")[1]}
    assert cas[fingerprint(CA)]["stolen_at"] and not cas[fingerprint(SECOND_CA)]["stolen_at"]
    assert [c["serves"] for c in cas.values()].count("platform") == 3
    who = groups(cloud, fingerprint(CA))
    assert {"FW-0001", "FW-0002", "FW-0003"} <= who["yes"]
    assert {"DEMO-0001", "MODEL-0001", "GW-0001"} <= who["unknown"], "theirs are in files, and no version tells of them"
    assert {"FW-0101", AT_THE_SITE} <= who["no"], "they trust their gateway's CA only"
    assert {"FW-0101", AT_THE_SITE} <= groups(cloud, fingerprint(CA, "gateways"))["yes"]
    stolen = cloud.db.execute("SELECT detail->>'sha256' FROM platform.audit WHERE action = 'ca_stolen'").fetchall()
    assert stolen == [(fingerprint(CA),)]


@pytest.mark.update
def test_an_update_takes_it_out_of_a_board(cloud):
    until(lambda: cloud.operator("GET", f"/devices/{UPDATED}")[1]["online"], timeout=90)
    status, why = cloud.maintainer("POST", "/rollouts", {"version": "1.4.0", "devices": [UPDATED]})
    assert status == 409 and "for good" in why["error"]
    board, site = (cloud.update(s, "1.4.0", no_way_back=True) for s in (UPDATED, AT_THE_SITE))
    for serial, order in ((UPDATED, board), (AT_THE_SITE, site)):
        until(lambda serial=serial, order=order: cloud.order_state(serial, order) == "installed", timeout=120)
    who = groups(cloud, fingerprint(CA))
    assert UPDATED in who["no"] and {"FW-0002", LEFT} <= who["yes"]
    second, gateways = groups(cloud, fingerprint(SECOND_CA)), groups(cloud, fingerprint(CA, "gateways"))
    assert UPDATED in second["yes"] and UPDATED in gateways["no"]
    # The same version has another file for the boards at a site. They still come by their gateway, and trust no CA more.
    assert AT_THE_SITE in second["no"] and AT_THE_SITE in gateways["yes"]


@pytest.mark.back
def test_they_all_come_back_to_the_real_cloud(cloud):
    """Each has registered anew since the broker was started just now, which takes it longer than this test takes to begin.
    `online` alone is no proof: it is left from before the broker stopped, as the worker heard of no disconnect. The steps
    after this one need DEMO-0001."""
    since = cloud.one("SELECT now()")
    here = ("SELECT count(*) FROM platform.device d JOIN platform.registration r ON r.id = d.registration "
            "WHERE d.online AND r.received_at > %s AND d.serial = ANY(%s)")
    back = [UPDATED, "FW-0002", LEFT, "DEMO-0001"]
    until(lambda: cloud.one(here, since, back) == len(back), timeout=150)
