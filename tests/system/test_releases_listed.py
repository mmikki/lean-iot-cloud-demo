"""What test.sh has the maker sign, as the cloud has it."""

import hashlib

from conftest import until


def test_releases_are_listed_with_what_they_do_to_older_ones(cloud):
    until(lambda: len(cloud.operator("GET", "/releases")[1]) == 3, timeout=60)
    status, releases = cloud.releaser("GET", "/releases")
    assert status == 200
    assert [(r["version"], r["counter"], r["shuts_out_older"]) for r in releases] == \
        [("1.3.0", 1, True), ("1.2.0", 0, False), ("1.1.0", 0, False)]
    for r in releases:
        # One file for each kind of board, as they trust others, and place in the flash.
        assert [(f["model"], f["place"]) for f in r["files"]] == [
            (m, p) for m in ("demo-firmware", "demo-site-firmware") for p in "AB"]
        for f in r["files"]:
            content = cloud.one("SELECT content FROM platform.release_file WHERE (version, model, place) = (%s, %s, %s)",
                                r["version"], f["model"], f["place"])
            assert (len(content), hashlib.sha256(content).hexdigest()) == (f["size"], f["sha256"])
    # Not by the API: it gives the newest 200 lines at most, and the other tests write there at the same time.
    added = cloud.db.execute("SELECT detail->>'version' FROM platform.audit WHERE action = 'release_added' "
                             "ORDER BY id").fetchall()
    assert added == [("1.1.0",), ("1.2.0",), ("1.3.0",)]
