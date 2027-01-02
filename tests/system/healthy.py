"""Run by test.sh at the end, after the database was away: whatever the tests did to the installation, no healthy device was
held without a person."""


def test_no_healthy_device_was_held(cloud):
    held = [s for s, in cloud.db.execute("SELECT DISTINCT serial FROM platform.audit "
                                         "WHERE action IN ('held_by_itself', 'shut_out_by_itself')")]
    assert held and not [s for s in held if not s.startswith("T-") and s != "worker"], held
    # Nor was the back end taken for the device of its name, which test_access has held once.
    assert not cloud.one("SELECT count(*) FROM platform.audit WHERE serial = 'worker' AND action = 'shut_out_by_itself'")
    # And they could have been: the broker refused them everything while the database was away.
    assert cloud.one("SELECT count(*) FROM platform.alarm WHERE kind = 'refused_publish' AND serial LIKE 'DEMO-%%'")
    assert not cloud.one("SELECT count(*) FROM platform.alarm WHERE kind = 'refused_subscribe' "
                         "AND serial ~ '^(DEMO|FW|MODEL|GW)-'")


def test_no_board_of_the_site_was_said_to_be_faulty(cloud):
    """Its broker was started again several times, and refuses everything until the site's program has given it the rules."""
    assert not cloud.one("SELECT count(*) FROM platform.alarm WHERE kind = 'denied_at_site' AND detail LIKE '%%FW-%%'")
    assert cloud.one("SELECT body->'devices'->'denied'->>'count' FROM platform.site_state WHERE gateway = 'GW-0001'") == "0"
