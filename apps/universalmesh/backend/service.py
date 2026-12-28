"""Background service: reads the gateways and asks repeaters for their page.

Two very different costs, kept apart on purpose:

* Reading a gateway (``/status``, ``/api/telemetry/overview`` and the page it
  already has) is network only. Every ``poll_interval_s``.
* Asking a Wijk for its page makes the gateway and the Wijk (and any repeater
  in between) transmit on LoRa, inside a legal duty cycle. Only on "Ask now"
  (once a minute per Wijk at most) or by itself every ``auto_ask_minutes``
  (an hour or more), for repeaters only, and through one gateway.

A command to a repeater (reboot, or DFU: Bluetooth update mode) also goes over
LoRa. It is only sent when an admin asks for it, never by itself and never
twice. The gateway signs it; its admin key is not known here.

All times inside are monotonic, and the page gets ages instead of times: a Pi
without a clock battery can jump in time after boot. Only the history for the
graphs has clock times, see ``history.py``.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import state
from .client import GatewayClient, GatewayError
from .history import CLOCK_IS_SET, History
from .page_parser import accepted_command, parse_page

logger = logging.getLogger(__name__)

ASK_COOLDOWN_S = 60          # per Wijk, whoever asks
ASK_TIMEOUT_S = 25           # an answer over a few hops takes seconds
ASK_CHECK_S = 2
AUTO_ASK_START_DELAY_S = 120  # a restarting Meshpoint must not keep the radio busy
AUTO_ASK_MAX_WIJK_AGE_S = 1800  # not heard for half an hour: asking is a waste
OFFLINE_AFTER_FAILURES = 2
PAGE_KEEP_S = 7 * 86400
COMMANDS = ("reboot", "dfu")
REPEATER = "WTW-RPT"
SIGNAL_EVERY_S = 600         # for the graphs, per Wijk and gateway
PRUNE_EVERY_S = 6 * 3600
DEFAULT_POSITION = (52.3676, 4.9041)   # what the firmware sends when nobody filled in a position

_MAC = re.compile(r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")

_STATUS_TEXT = ("version", "nodeName", "myMac", "ip", "channel", "clusterName", "lastEvent")
_STATUS_NUMBERS = (
    "role", "loraBand", "wifiChannel", "tx", "rx", "loraTx", "loraRx", "lastLoRaRssi",
    "fwdMesh", "fwdLoRa", "roamingForwarded", "emergency112", "lat", "lon", "meshChannel",
)
_STATUS_FLAGS = (
    "wifiConnected", "mqttConnected", "standaloneCoordinator", "clusterMode",
    "loraWtwEnabled", "allowRoaming", "ethConnected",
)


class AskError(Exception):
    """An "Ask now" or a command that can't be done: HTTP status + message for the page."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if value == value and abs(value) < 1e15 else None   # no NaN / inf


def _text(value: Any, limit: int = 80) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _mac(value: Any) -> str:
    text = _text(value, 17).upper()
    return text if _MAC.match(text) and text not in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF") else ""


def _entries(value: Any) -> list[dict]:
    return [x for x in value if isinstance(x, dict)][:200] if isinstance(value, list) else []


def position(lat: Any, lon: Any) -> list[float] | None:
    """[lat, lon], or None when it is not a place that somebody filled in."""
    lat, lon = _number(lat), _number(lon)
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
        return None
    for unset in ((0, 0), DEFAULT_POSITION):
        if abs(lat - unset[0]) < 0.00005 and abs(lon - unset[1]) < 0.00005:
            return None
    return [lat, lon]


def clean_status(raw: dict) -> dict:
    out: dict = {key: _text(raw.get(key)) for key in _STATUS_TEXT}
    out.update({key: _number(raw.get(key)) for key in _STATUS_NUMBERS})
    out.update({key: raw.get(key) is True for key in _STATUS_FLAGS})
    return out


def clean_clients(raw: dict) -> list[dict]:
    return [
        {
            "mac": _mac(c.get("mac")), "name": _text(c.get("name")),
            "roaming": c.get("isRoaming") is True, "via": _mac(c.get("viaWijkMac")),
            "firmware": _text(c.get("fwVersion")), "messages": _number(c.get("msgs")),
            "age_sec": _number(c.get("ageSec")) or 0,
        }
        for c in _entries(raw.get("activeClients")) if _mac(c.get("mac"))
    ]


def clean_wijks(raw: dict) -> list[dict]:
    return [
        {
            "mac": _mac(w.get("wijkMac")), "name": _text(w.get("name")),
            "role": _text(w.get("role"), 12), "next_hop": _mac(w.get("nextHopMac")),
            "clients": _number(w.get("clients")), "hops": _number(w.get("hops")),
            "rssi": _number(w.get("rssi")), "lat": _number(w.get("lat")), "lon": _number(w.get("lon")),
            "age_sec": _number(w.get("ageSec")) or 0,
        }
        for w in _entries(raw.get("knownWijks")) if _mac(w.get("wijkMac"))
    ]


@dataclass
class _Gateway:
    config: dict
    client: Any
    status: dict = field(default_factory=dict)
    clients: list[dict] = field(default_factory=list)
    wijks: list[dict] = field(default_factory=list)
    uptime_sec: int | float | None = None
    read_at: float | None = None        # last good answer
    failures: int = 0
    error: str = ""
    asking: bool = False
    looked_up: set[str] = field(default_factory=set)   # pages fetched from its memory

    @property
    def online(self) -> bool:
        return self.read_at is not None and self.failures < OFFLINE_AFTER_FAILURES

    @property
    def can_ask(self) -> bool:
        return getattr(self.client, "can_ask", True)

    @property
    def can_command(self) -> bool:
        return getattr(self.client, "can_command", False)

    @property
    def label(self) -> str:
        return self.config["name"] or self.status.get("nodeName") or self.config["url"]


class UniversalMeshService:
    def __init__(
        self, client_factory: Callable[..., Any] = GatewayClient,
        clock: Callable[[], float] = time.monotonic,
        history: History | None = None, wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._client_factory = client_factory
        self._clock = clock
        self._gateways: dict[str, _Gateway] = {}
        self._pages: dict[str, dict] = {}     # Wijk MAC -> {text, parsed, at, via}
        self._asks: dict[str, dict] = {}      # Wijk MAC -> {state, error, at, auto, via}
        self._commands: dict[str, dict] = {}  # Wijk MAC -> {op, state, error, at}
        self._tasks: set[asyncio.Task] = set()
        self._loop_task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._started_at = clock()
        self._history = history
        self._wall_clock = wall_clock
        self._new_battery: list[tuple] = []   # (mac, at, percent, mv), not in the history yet
        self._signal_at: dict[tuple[str, str], float] = {}   # (Wijk, gateway) -> last one in the history
        self._pruned_at: float | None = None

    # -- life cycle ---------------------------------------------------------

    async def start(self) -> None:
        self._started_at = self._clock()
        if self._history:
            try:
                await self._history.ensure_schema()
            except Exception:  # noqa: BLE001 -- no graphs is no reason to stop the rest
                logger.exception("universalmesh: no history, the database can't be used")
                self._history = None
        self._sync_gateways()
        self._loop_task = asyncio.create_task(self._run(), name="universalmesh-poll")

    async def stop(self) -> None:
        tasks = [t for t in (self._loop_task, *self._tasks) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._loop_task = None

    def reload(self) -> None:
        """Settings changed: use them now."""
        self._sync_gateways()
        self._wake.set()

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self.poll_once()
            except Exception:  # noqa: BLE001 -- the loop must survive anything
                logger.exception("universalmesh: poll failed")
            try:
                await asyncio.wait_for(self._wake.wait(), state.poll_interval_s())
            except (TimeoutError, asyncio.TimeoutError):
                pass

    def _sync_gateways(self) -> None:
        wanted = {g["url"]: g for g in state.gateways()}
        for url in list(self._gateways):
            if url not in wanted:
                del self._gateways[url]
        ordered: dict[str, _Gateway] = {}
        for url, config in wanted.items():
            login = (config.get("username", ""), config.get("password", ""))
            known = self._gateways.get(url)
            if known is None:
                known = _Gateway(config, self._client_factory(url, *login))
            elif login != (known.config.get("username", ""), known.config.get("password", "")):
                known.client = self._client_factory(url, *login)
            known.config = config
            ordered[url] = known
        self._gateways = ordered

    # -- reading (network only) --------------------------------------------

    async def poll_once(self) -> None:
        await asyncio.gather(*(self._read(g) for g in list(self._gateways.values())))
        self._forget_old_pages()
        self._auto_ask()
        await self._save_history()

    async def _read(self, gateway: _Gateway) -> None:
        try:
            raw = await asyncio.to_thread(gateway.client.status)
            if "nodeName" not in raw or "myMac" not in raw:
                raise GatewayError("The answer is not from a UniversalMesh gateway")
        except GatewayError as exc:
            gateway.failures += 1
            gateway.error = str(exc)
            return
        gateway.status = clean_status(raw)
        gateway.clients = clean_clients(raw)
        gateway.wijks = clean_wijks(raw)
        gateway.read_at = self._clock()
        gateway.failures = 0
        gateway.error = ""
        try:
            overview = await asyncio.to_thread(gateway.client.overview)
            gateway.uptime_sec = _number(overview.get("uptimeSec"))
        except GatewayError:
            gateway.uptime_sec = None     # older firmware: the rest still works
        for wijk in gateway.wijks if gateway.can_ask else []:
            if wijk["mac"] not in gateway.looked_up:
                await self._look_up_page(gateway, wijk["mac"])

    async def _look_up_page(self, gateway: _Gateway, mac: str) -> None:
        """Take over a page the gateway already has, e.g. after a restart here."""
        try:
            page = await asyncio.to_thread(gateway.client.stored_page, mac)
        except GatewayError:
            return
        gateway.looked_up.add(mac)
        if page:
            self._store_page(gateway, mac, page)

    def _store_page(self, gateway: _Gateway, mac: str, page: dict) -> None:
        if accepted_command(page["text"]):
            return                            # an answer to a command, not a status
        at = self._clock() - page["age_sec"]
        known = self._pages.get(mac)
        if known and known["at"] >= at:
            return
        self._pages[mac] = {
            "text": page["text"], "parsed": parse_page(page["text"]), "at": at, "via": gateway.label,
        }
        parsed = self._pages[mac]["parsed"]
        if self._history and "battery_percent" in parsed:
            self._new_battery.append((mac, at, parsed["battery_percent"], parsed["battery_mv"]))

    def _forget_old_pages(self) -> None:
        now = self._clock()
        for mac in [m for m, p in self._pages.items() if now - p["at"] > PAGE_KEEP_S]:
            del self._pages[mac]

    # -- history, for the graphs -------------------------------------------

    def _new_signals(self) -> list[tuple]:
        found = []
        for gateway in self._gateways.values():
            own = _mac(gateway.status.get("myMac"))
            if not own or gateway.failures or gateway.read_at is None:
                continue
            for wijk in gateway.wijks:
                if not wijk["rssi"] or wijk["hops"] is None or wijk["hops"] > 1:
                    continue
                heard_at = gateway.read_at - wijk["age_sec"]
                last = self._signal_at.get((wijk["mac"], own))
                if (self._clock() - heard_at <= SIGNAL_EVERY_S) if last is None else (heard_at - last >= SIGNAL_EVERY_S):
                    self._signal_at[wijk["mac"], own] = heard_at
                    found.append((wijk["mac"], own, heard_at, wijk["rssi"]))
        return found

    async def _save_history(self) -> None:
        wall = self._wall_clock()
        if not self._history or wall < CLOCK_IS_SET:
            return
        offset = wall - self._clock()          # monotonic -> clock time
        battery, self._new_battery = self._new_battery, []
        signal = self._new_signals()
        try:
            if battery or signal:
                await self._history.add([(mac, at + offset, percent, mv) for mac, at, percent, mv in battery],
                                        [(mac, own, at + offset, rssi) for mac, own, at, rssi in signal])
            if self._pruned_at is None or self._clock() - self._pruned_at >= PRUNE_EVERY_S:
                self._pruned_at = self._clock()
                await self._history.prune(wall)
        except Exception:  # noqa: BLE001 -- a full disk must not stop the reading
            logger.exception("universalmesh: the history could not be saved")

    async def history(self, mac: str, hours: int) -> dict:
        mac = _mac(mac)
        if not mac:
            raise AskError(400, "That is not a Wijk address")
        if not self._history:
            raise AskError(503, "There is no history: Meshpoint's database can't be used")
        found = await self._history.read(mac, hours, self._wall_clock())
        names = {_mac(g.status.get("myMac")): g.label for g in self._gateways.values()}
        return {
            "battery": found["battery"],
            "signal": [{"gateway": names.get(own, own), **line} for own, line in found["signal"].items()],
        }

    # -- asking (LoRa airtime) ---------------------------------------------

    def _routes(self, mac: str) -> list[tuple[_Gateway, dict]]:
        """The gateways that know this Wijk, best way first."""
        found = [
            (g, w) for g in self._gateways.values() if g.online
            for w in g.wijks if w["mac"] == mac
        ]
        return sorted(found, key=lambda x: (
            x[1]["hops"] if x[1]["hops"] is not None else 99, -(x[1]["rssi"] or -999)))

    def _cooldown_left(self, mac: str) -> int:
        ask = self._asks.get(mac)
        if not ask:
            return 0
        return max(0, int(ASK_COOLDOWN_S - (self._clock() - ask["at"]) + 0.999))

    def ask(self, mac: str, *, auto: bool = False) -> None:
        """Ask a Wijk for its status page; the answer is collected in the background."""
        mac = _mac(mac)
        if not mac:
            raise AskError(400, "That is not a Wijk address")
        routes = self._routes(mac)
        if not routes:
            raise AskError(409, "No gateway that is online knows this Wijk right now")
        routes = [(g, w) for g, w in routes if g.can_ask]
        if not routes:
            raise AskError(409, "This gateway needs newer firmware to ask for status pages")
        if left := self._cooldown_left(mac):
            raise AskError(429, f"This Wijk was just asked. Try again in {left} seconds")
        free = [g for g, _w in routes if not g.asking]
        if not free:
            raise AskError(409, "The gateway is still waiting for another Wijk")
        gateway = free[0]
        gateway.asking = True
        self._asks[mac] = {
            "state": "asking", "error": "", "at": self._clock(), "auto": auto, "via": gateway.label,
        }
        task = asyncio.create_task(self._collect(gateway, mac), name="universalmesh-ask")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _collect(self, gateway: _Gateway, mac: str) -> None:
        ask = self._asks[mac]
        try:
            sent_at = self._clock()
            if not await asyncio.to_thread(gateway.client.request_page, mac):
                ask.update(state="failed", error="The gateway could not send it (LoRa off, or its airtime is used up)")
                return
            while self._clock() - sent_at < ASK_TIMEOUT_S:
                await asyncio.sleep(ASK_CHECK_S)
                try:
                    page = await asyncio.to_thread(gateway.client.stored_page, mac)
                except GatewayError:
                    continue              # one missed check is no reason to stop
                if page and page["age_sec"] <= self._clock() - sent_at and not accepted_command(page["text"]):
                    self._store_page(gateway, mac, page)
                    ask.update(state="answered")
                    await self._save_history()
                    return
            ask.update(state="no_answer", error="No answer. It can be out of range or off")
        except GatewayError as exc:
            ask.update(state="failed", error=str(exc))
        except Exception:  # noqa: BLE001
            logger.exception("universalmesh: asking %s failed", mac)
            ask.update(state="failed", error="Something went wrong, see the Meshpoint log")
        finally:
            gateway.asking = False
            if ask["state"] == "asking":       # cancelled
                ask.update(state="failed", error="Stopped")

    # -- commands (LoRa airtime, admin only) --------------------------------

    async def command(self, mac: str, op: str) -> str:
        """Send ``reboot`` or ``dfu`` to a repeater through one gateway, and give the name of that gateway.
        Returns when the gateway has sent it; the confirmation is collected in the background."""
        mac = _mac(mac)
        if not mac or op not in COMMANDS:
            raise AskError(400, "That is not a Wijk address or a known command")
        if op == "dfu" and not state.allow_dfu():
            raise AskError(403, "DFU is switched off on the Settings tab")
        routes = self._routes(mac)
        if not routes:
            raise AskError(409, "No gateway that is online knows this Wijk right now")
        if not any(w["role"] == REPEATER for _g, w in routes):
            raise AskError(409, "Only a repeater takes this command")
        able = [g for g, w in routes if g.can_command and w["role"] == REPEATER]
        if not able:
            raise AskError(409, "This needs a gateway with an admin key, and its login on the Settings tab")
        free = [g for g in able if not g.asking]
        if not free or self._commands.get(mac, {}).get("state") == "sent":
            raise AskError(409, "Still waiting for another answer, try again in a moment")
        gateway = free[0]
        gateway.asking = True
        sent_at = self._clock()
        command = {"op": op, "state": "sent", "error": "", "at": sent_at}
        self._commands[mac] = command
        try:
            await asyncio.to_thread(gateway.client.send_command, mac, op)
        except BaseException as exc:
            gateway.asking = False
            command.update(state="failed", error=str(exc) if isinstance(exc, GatewayError) else "Something went wrong")
            if isinstance(exc, GatewayError):
                raise AskError(502, str(exc)) from exc
            raise
        task = asyncio.create_task(self._confirm(gateway, mac, command), name="universalmesh-command")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return gateway.label

    async def _confirm(self, gateway: _Gateway, mac: str, command: dict) -> None:
        try:
            while self._clock() - command["at"] < ASK_TIMEOUT_S:
                await asyncio.sleep(ASK_CHECK_S)
                try:
                    page = await asyncio.to_thread(gateway.client.stored_page, mac)
                except GatewayError:
                    continue
                if page and page["age_sec"] <= self._clock() - command["at"] \
                        and accepted_command(page["text"]) == command["op"]:
                    command.update(state="accepted")
                    return
            command.update(state="no_answer")
        finally:
            gateway.asking = False
            if command["state"] == "sent":     # cancelled
                command.update(state="no_answer")

    def _auto_ask(self) -> None:
        minutes = state.auto_ask_minutes()
        now = self._clock()
        if not minutes or now - self._started_at < AUTO_ASK_START_DELAY_S:
            return
        for wijk in self._merged_wijks():
            if not wijk["is_repeater"] or not wijk["can_ask"]:
                continue
            if next(r["age_sec"] for r in wijk["routes"] if r["can_ask"]) > AUTO_ASK_MAX_WIJK_AGE_S:
                continue
            page, ask = self._pages.get(wijk["mac"]), self._asks.get(wijk["mac"])
            last = max((x["at"] for x in (page, ask) if x), default=None)
            if last is not None and now - last < minutes * 60:
                continue
            try:
                self.ask(wijk["mac"], auto=True)
            except AskError as exc:
                logger.debug("universalmesh: %s not asked: %s", wijk["mac"], exc)
                continue
            return        # one per round, so that several repeaters don't answer at once

    # -- for the page -------------------------------------------------------

    def _positions(self) -> dict[str, list[float]]:
        """Where the Wijks are: what a gateway says about itself first, else who heard it last."""
        found: dict[str, tuple[float, list[float]]] = {}
        for gateway in self._gateways.values():
            if gateway.read_at is None:
                continue
            own, where = _mac(gateway.status.get("myMac")), position(gateway.status.get("lat"), gateway.status.get("lon"))
            if own and where:
                found[own] = (float("inf"), where)
            for wijk in gateway.wijks:
                where, heard_at = position(wijk["lat"], wijk["lon"]), gateway.read_at - wijk["age_sec"]
                if where and heard_at > found.get(wijk["mac"], (float("-inf"),))[0]:
                    found[wijk["mac"]] = (heard_at, where)
        return {mac: where for mac, (_at, where) in found.items()}

    def _merged_wijks(self) -> list[dict]:
        """Every Wijk once, whichever gateways know it."""
        now = self._clock()
        merged: dict[str, dict] = {}
        for gateway in self._gateways.values():
            if gateway.read_at is None:
                continue
            for wijk in gateway.wijks:
                merged.setdefault(wijk["mac"], {
                    "mac": wijk["mac"], "name": wijk["name"], "role": wijk["role"], "routes": [],
                })
        for mac, page in self._pages.items():
            if mac not in merged:     # not known any more, but its last page still tells something
                merged[mac] = {"mac": mac, "name": page["parsed"].get("name", ""), "role": "", "routes": []}
        for mac, wijk in merged.items():
            wijk["routes"] = [
                {
                    "gateway": g.label, "hops": w["hops"], "rssi": w["rssi"], "can_ask": g.can_ask,
                    "can_command": g.can_command and w["role"] == REPEATER,
                    "age_sec": int(w["age_sec"] + now - (g.read_at or now)),
                }
                for g, w in self._routes(mac)
            ]
            wijk["can_ask"] = any(r["can_ask"] for r in wijk["routes"])
            wijk["can_command"] = any(r["can_command"] for r in wijk["routes"])
            page = self._pages.get(mac)
            wijk["is_repeater"] = wijk["role"] == REPEATER or (
                not wijk["role"] and bool(page) and "(WTW repeater)" in page["text"].split("\n")[0])
        return sorted(merged.values(), key=lambda w: (not w["is_repeater"], w["name"].lower(), w["mac"]))

    def snapshot(self) -> dict:
        now = self._clock()
        positions = self._positions()
        gateways = []
        for url, gateway in self._gateways.items():
            since = None if gateway.read_at is None else now - gateway.read_at
            gateways.append({
                "url": url, "name": gateway.label, "online": gateway.online,
                "error": gateway.error, "can_ask": gateway.can_ask,
                "firmware": "UniversalMeshGui" if getattr(gateway.client, "is_gui", False) else "",
                "last_ok_sec": None if since is None else int(since),
                "uptime_sec": None if gateway.uptime_sec is None or since is None
                else int(gateway.uptime_sec + (since if gateway.online else 0)),
                "status": gateway.status, "position": positions.get(_mac(gateway.status.get("myMac"))),
                "clients": [{**c, "age_sec": int(c["age_sec"] + (since or 0))} for c in gateway.clients],
                "wijks": [{**w, "age_sec": int(w["age_sec"] + (since or 0))} for w in gateway.wijks],
            })
        wijks = []
        for wijk in self._merged_wijks():
            page, ask = self._pages.get(wijk["mac"]), self._asks.get(wijk["mac"])
            command = self._commands.get(wijk["mac"])
            wijks.append({
                **wijk, "position": positions.get(wijk["mac"]),
                "page": None if not page else {
                    "text": page["text"], "parsed": page["parsed"], "via": page["via"],
                    "age_sec": int(now - page["at"]),
                },
                "ask": None if not ask else {
                    "state": ask["state"], "error": ask["error"], "auto": ask["auto"],
                    "age_sec": int(now - ask["at"]),
                },
                "command": None if not command else {
                    "op": command["op"], "state": command["state"], "error": command["error"],
                    "age_sec": int(now - command["at"]),
                },
                "cooldown_sec": self._cooldown_left(wijk["mac"]),
            })
        return {"gateways": gateways, "wijks": wijks, "auto_ask_minutes": state.auto_ask_minutes(),
                "allow_dfu": state.allow_dfu()}

    def summary(self) -> dict:
        """The little that the topbar chip needs."""
        gateways = list(self._gateways.values())
        online = [g for g in gateways if g.online]
        known = {w["mac"] for g in online for w in g.wijks}
        repeaters = {w["mac"] for g in online for w in g.wijks if w["role"] == REPEATER}
        return {
            "configured": len(gateways), "online": len(online),
            "name": gateways[0].label if len(gateways) == 1 else "",
            "wijks": len(known - repeaters), "repeaters": len(repeaters),     # a repeater is a Wijk too
        }
