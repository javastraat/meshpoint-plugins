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

from . import gui_firmware

TIMEOUT_S = 6
MAX_BYTES = 256 * 1024


class GatewayError(Exception):
    """A request that failed, with a message fit for the page.
    ``code`` is the HTTP status, if the gateway gave one."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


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
        self._gui = False            # UniversalMeshGui firmware, found out by status()
        self._gui_system: dict = {}
        self._gui_can_ask = False
        self._gui_can_command = False
        self._gui_position: tuple | None = None      # None = not asked yet

    @property
    def is_gui(self) -> bool:
        return self._gui

    @property
    def can_ask(self) -> bool:
        """Can this firmware ask a Wijk for its status page?"""
        return not self._gui or self._gui_can_ask

    @property
    def can_command(self) -> bool:
        """Can it send a command to a repeater? That always needs a login on the gateway. The original firmware
        doesn't say whether it has an admin key: without one it refuses the command."""
        return bool(self._auth) and (not self._gui or self._gui_can_command)

    def status(self) -> dict:
        if self._gui:
            try:
                return self._gui_status()
            except GatewayError as exc:
                if self._has_no_page(exc):
                    self._gui = False          # other firmware on it since: look again next time
                raise
        try:
            return self._json("/status")
        except GatewayError as exc:
            # A wrong login is not tried on a second page: that counts double for a lockout
            if not self._has_no_page(exc) and (exc.code != 401 or self._auth):
                raise
            try:
                found = self._gui_status()
            except GatewayError as gui_exc:
                raise (exc if self._has_no_page(gui_exc) else gui_exc) from exc
            self._gui = True
            return found

    @staticmethod
    def _has_no_page(exc: GatewayError) -> bool:
        return exc.code in (404, 500, 501)     # UniversalMeshGui gives 500 for a page it doesn't have

    def _gui_status(self) -> dict:
        wijks = self._json("/api/wijks")
        if not gui_firmware.is_gui(wijks):
            raise GatewayError("The answer is not from a UniversalMesh gateway")
        nodes = self._json("/api/nodes")
        before, self._gui_system = self._gui_system, self._json("/api/status")
        self._read_gui_position(before)
        self._gui_can_ask = gui_firmware.can_ask(wijks)
        self._gui_can_command = gui_firmware.can_command(wijks)
        return {**gui_firmware.to_status(wijks, nodes, self._gui_system),
                **dict(zip(("lat", "lon"), self._gui_position or ()))}

    def _read_gui_position(self, before: dict) -> None:
        """This firmware only tells its own position in its settings, and those need a login. Saving them restarts
        it, so once per start is enough."""
        if gui_firmware.restarted(before, self._gui_system):
            self._gui_position = None
        if not self._auth or self._gui_position is not None:
            return
        try:
            settings = self._json("/api/settings")
            self._gui_position = (settings.get("lat"), settings.get("lon"))
        except GatewayError as exc:
            if exc.code is not None:
                self._gui_position = ()         # older firmware without that page

    def overview(self) -> dict:
        if self._gui:
            return gui_firmware.uptime(self._gui_system)
        return self._json("/api/telemetry/overview")

    def request_page(self, mac: str) -> bool:
        """Have the gateway ask a Wijk for its status page. Costs LoRa airtime."""
        return bool(self._json("/wijk_page", {"wijkMac": mac}).get("ok"))

    def send_command(self, mac: str, op: str) -> None:
        """Have the gateway send ``reboot`` or ``dfu`` to a repeater, signed with the admin key that only the
        gateway has. Raises GatewayError with the reason when it was not sent."""
        answer = self._json("/wijk_admin", {"wijkMac": mac, "op": op})
        if answer.get("ok") is not True:
            reason = answer.get("error")
            raise GatewayError("The gateway did not send it: "
                               + (reason[:120] if isinstance(reason, str) and reason else "no reason given"))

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
        if form is not None:
            request.add_header("X-UM-CLI", "1")     # the original firmware wants this from anything but its own page
        try:
            with _opener.open(request, timeout=TIMEOUT_S) as response:
                body = response.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            try:
                no_password_yet = exc.code == 401 and b'"setup"' in exc.read(200)
            except Exception:  # noqa: BLE001
                no_password_yet = False
            exc.close()
            if no_password_yet:
                raise GatewayError(
                    "The gateway has no password yet: open its own page and choose one", 401) from exc
            if exc.code == 401:
                raise GatewayError(
                    "The gateway doesn't accept this login: check it on the Settings tab" if self._auth
                    else "The gateway wants a login: fill it in on the Settings tab", 401) from exc
            if exc.code == 429:
                raise GatewayError(
                    "Too many wrong passwords, the gateway doesn't accept a login for a moment", 429) from exc
            if exc.code == 404:
                raise GatewayError("This firmware doesn't have that page (404)", 404) from exc
            raise GatewayError(f"The gateway answered HTTP {exc.code}", exc.code) from exc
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
