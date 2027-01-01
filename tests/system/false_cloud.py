"""Whoever stole the first platform CA's key poses as the cloud, at the broker's own address, while the broker is stopped
(test.sh). A board with the release that dropped that CA says nothing to it. One without still does."""

from drop_ca import LEFT, UPDATED
from other_gateway import visits


def test_only_a_board_that_still_trusts_the_stolen_ca_is_fooled():
    came_from = []

    def speak(said):
        return {n for n, b in said if b == b"\x10"}

    def refused(said):
        """A refusal doesn't say whose it is, and the worker looks at this certificate too. But the three boards have one
        address, and the other two speak."""
        boards = {a for a, (n, _) in zip(came_from, said, strict=True) if n in ("FW-0002", LEFT)}
        return [a for a, (_, b) in zip(came_from, said, strict=True) if a in boards and "UNKNOWN_CA" in str(b)]

    def enough(said):
        return speak(said) >= {"FW-0002", LEFT} and len(refused(said)) >= 2
    said = visits("emqx.internal", enough, "platform", longest=150, addresses=came_from)
    assert enough(said), list(zip(came_from, said, strict=True))
    assert UPDATED not in speak(said), said
