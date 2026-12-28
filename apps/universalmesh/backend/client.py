"""Small blocking HTTP client for one UniversalMesh gateway (stdlib only).

The gateway is an ESP32 with a one-request-at-a-time web server: short
timeouts, small answers, no redirects. The service calls this in a thread.
"""

from __future__ import annotations

import base64
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT_S = 6
MAX_BYTES = 256 * 1024


class GatewayError(Exception):
    """A request that failed, with a message fit for the page."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


# No proxy from the environment: a gateway is on the local network
_opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


class GatewayClient:
    def __init__(self, url: str, username: str = "", password: str = "") -> None:
        self._url = url
        self._auth = ""
        if password:
            token = base64.b64encode(f"{username}:{password}".encode()).decode()
            self._auth = f"Basic {token}"

    def status(self) -> dict:
        return self._json("/status")

    def overview(self) -> dict:
        return self._json("/api/telemetry/overview")

    def request_page(self, mac: str) -> bool:
        """Have the gateway ask a Wijk for its status page. Costs LoRa airtime."""
        return bool(self._json("/wijk_page", {"wijkMac": mac}).get("ok"))

    def stored_page(self, mac: str) -> dict | None:
        """The last page the gateway received from that Wijk. No airtime."""
        answer = self._json("/wijk_page?" + urllib.parse.urlencode({"wijkMac": mac}))
        if not answer.get("ok") or not isinstance(answer.get("text"), str):
            return None
        try:
            age = max(0, int(answer.get("ageSec") or 0))
        except (TypeError, ValueError):
            age = 0
        return {"text": answer["text"][:1000], "age_sec": age}

    def _json(self, path: str, form: dict | None = None) -> dict:
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        request = urllib.request.Request(self._url + path, data=data)
        request.add_header("Accept", "application/json")
        if self._auth:
            request.add_header("Authorization", self._auth)
        try:
            with _opener.open(request, timeout=TIMEOUT_S) as response:
                body = response.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 401:
                raise GatewayError(
                    "The gateway doesn't accept this login: check it on the Settings tab" if self._auth
                    else "The gateway wants a login: fill it in on the Settings tab") from exc
            if exc.code == 404:
                raise GatewayError("This firmware doesn't have that page (404)") from exc
            raise GatewayError(f"The gateway answered HTTP {exc.code}") from exc
        except (TimeoutError, socket.timeout) as exc:
            raise GatewayError("No answer in time") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise GatewayError("No answer in time") from exc
            if isinstance(exc.reason, socket.gaierror):
                raise GatewayError("That host name is not known on this network") from exc
            raise GatewayError("Can't connect to the gateway") from exc
        except Exception as exc:  # noqa: BLE001 -- a reset halfway, a broken HTTP answer
            raise GatewayError("The connection to the gateway broke off") from exc
        if len(body) > MAX_BYTES:
            raise GatewayError("The answer is too big for a UniversalMesh gateway")
        try:
            parsed = json.loads(body.decode("utf-8", "replace"))
        except ValueError as exc:
            raise GatewayError("The answer is not from a UniversalMesh gateway") from exc
        if not isinstance(parsed, dict):
            raise GatewayError("The answer is not from a UniversalMesh gateway")
        return parsed
