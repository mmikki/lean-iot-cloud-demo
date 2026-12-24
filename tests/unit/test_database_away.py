"""Whose fault a failed statement is: the database's, and it is tried again
later, or the message's, and it is dropped with an alarm."""

import psycopg
import pytest
from demo.handlers import database_away


@pytest.mark.parametrize("error, away", [
    (psycopg.errors.AdminShutdown, True), (psycopg.OperationalError, True), (psycopg.InterfaceError, True),
    (psycopg.errors.DiskFull, True), (psycopg.errors.ProgramLimitExceeded, False), (psycopg.DataError, False),
    (KeyError, False)])
def test_whose_fault_it_is(error, away):
    assert database_away(error("x")) is away
