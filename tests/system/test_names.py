"""Nobody needs a name lookup (A-13): there is no name server on this
network, and all the other tests, the restarts too, pass without one."""

import socket

import pytest


def test_nobody_answers_for_a_name():
    """The worker is on this network, and in nobody's hosts file."""
    with pytest.raises(OSError):
        socket.getaddrinfo("worker", None)
