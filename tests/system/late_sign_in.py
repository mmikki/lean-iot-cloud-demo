"""Run last: it uses up the sign-ins of the next minute."""

from conftest import Api


def test_guessing_passwords_is_slowed_down():
    nobody = Api()
    codes = [nobody("POST", "/session", {"name": n, "password": "guess"})[0] for n in ["operator", "nobody"] * 6]
    assert codes == [401] * 10 + [429] * 2
    assert nobody("POST", "/session", {"name": "x' OR 1=1 --", "password": "x"})[0] == 429
