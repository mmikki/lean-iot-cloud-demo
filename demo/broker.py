"""What the worker asks of EMQX itself, over its REST API: end a session, and
shut a device out. All of it is here, so that another broker is another
file. The access rules aren't: EMQX reads them from the database."""

from __future__ import annotations

import httpx

from .address import Address, Unknown

OURS = "demo-worker"


class BrokerError(Exception):
    pass


class Emqx:
    def __init__(self, url: str, secret: str):
        self.url = httpx.URL(f"{url}/api/v5/")
        self.address = Address(self.url.host)
        # No step may take longer than this. The API is plain HTTP inside
        # the installation's own network, so an address does for the name.
        self.http = httpx.Client(auth=("worker", secret), timeout=httpx.Timeout(5, connect=2))

    def _ask(self, method: str, path: str, ok: tuple[int, ...], **kw) -> httpx.Response:
        try:
            address = self.address.now()
            url = self.url.copy_with(host=address).join(path.lstrip("/"))
            r = self.http.request(method, url, **kw)
        except Unknown as e:
            raise BrokerError(f"the broker's API can't be asked: {e}") from None
        except httpx.HTTPError as e:
            if isinstance(e, httpx.ConnectError | httpx.ConnectTimeout):
                self.address.forget(address)
            raise BrokerError(f"the broker's API didn't answer: {type(e).__name__}") from None
        if r.status_code not in ok:
            raise BrokerError(f"the broker's API answered {r.status_code}")
        return r

    def end_session(self, serial: str) -> None:
        """Disconnect, and forget the session with its subscriptions and what
        was queued. 404: there is none."""
        self._ask("DELETE", f"/clients/d:{serial}", (204, 404))

    def shut_out(self, serial: str) -> None:
        # EMQX answers 400 if it is banned already: then that is what we want.
        self._ask("POST", "/banned", (200, 400), json={"as": "username", "who": serial, "by": OURS,
                                                       "reason": "blocked", "until": "infinity"})
        if serial not in self.shut_out_now():
            raise BrokerError("the broker didn't take the ban")

    def let_in(self, serial: str) -> None:
        self._ask("DELETE", f"/banned/username/{serial}", (204, 404))

    def shut_out_now(self) -> set[str]:
        return {b["who"] for b in self._all("/banned") if b["as"] == "username" and b["by"] == OURS}

    def connected(self) -> set[str]:
        return {c["username"] for c in self._all("/clients") if c["connected"] and c["listener"] == "ssl:devices"}

    def _all(self, path: str):
        page = 1
        while True:
            data = self._ask("GET", path, (200,), params={"limit": 500, "page": page}).json()["data"]
            yield from data
            if len(data) < 500:
                return
            page += 1
