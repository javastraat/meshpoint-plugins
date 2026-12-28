"""Gateways with the UniversalMeshGui firmware (javastraat/UniversalMeshGui).

It is on the same mesh as the original UniversalMesh firmware, but its web
server has other pages: ``/api/wijks``, ``/api/nodes`` and ``/api/status``.
This puts their answers in the form of UniversalMesh's ``/status``, so that the
rest of the plugin doesn't have to know the difference.

Asking a Wijk for its status page works the same (``/wijk_page``), but only in
versions since 2026-12-28. Those say ``pages: true`` in ``/api/wijks``, and
``admin: true`` when they have an admin key for commands to repeaters.
"""

from __future__ import annotations

_ROLES = {1: "COORD", 2: "WTW-GW", 3: "WTW-RPT"}     # as UniversalMesh names them


def is_gui(wijks: dict) -> bool:
    return isinstance(wijks.get("wijks"), list) and "mac" in wijks and "name" in wijks


def can_ask(wijks: dict) -> bool:
    return wijks.get("pages") is True


def can_command(wijks: dict) -> bool:
    return wijks.get("admin") is True


def _dicts(value: object) -> list[dict]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _band(mhz: object) -> int | None:
    if isinstance(mhz, bool) or not isinstance(mhz, (int, float)):
        return None
    return 1 if 430 <= mhz < 440 else 2 if 863 <= mhz < 870 else None


def _wijk(raw: dict) -> dict:
    role = raw.get("role")
    return {
        "wijkMac": raw.get("mac"), "name": raw.get("name"), "nextHopMac": raw.get("via"),
        "role": _ROLES.get(role, "NODE") if isinstance(role, int) else "",
        "hops": raw.get("hops"), "clients": raw.get("clients"), "rssi": raw.get("rssi"),
        "lat": raw.get("lat"), "lon": raw.get("lon"), "ageSec": raw.get("age_s"),
    }


def _client(raw: dict) -> dict:
    return {
        "mac": raw.get("mac"), "name": raw.get("name"), "ageSec": raw.get("last_seen_seconds_ago"),
        "fwVersion": "UM v2" if raw.get("proto") == 2 else "UM v1",
    }


def to_status(wijks: dict, nodes: dict, system: dict) -> dict:
    # Its node table also has the gateway itself and Wijks that it heard nearby
    others = {str(w.get("mac")).upper() for w in [wijks, *_dicts(wijks.get("wijks"))]}
    clients = [n for n in _dicts(nodes.get("nodes")) if str(n.get("mac")).upper() not in others]
    lora = wijks.get("lora") if isinstance(wijks.get("lora"), dict) else {}
    return {
        "nodeName": wijks.get("name"), "myMac": wijks.get("mac"),
        "clusterMode": wijks.get("cluster"),
        "mqttConnected": wijks.get("mqtt"), "standaloneCoordinator": wijks.get("mqtt_on") is False,
        "loraWtwEnabled": lora.get("on"), "loraBand": _band(lora.get("mhz")),
        "loraTx": lora.get("tx"), "loraRx": lora.get("rx"), "lastLoRaRssi": lora.get("rssi"),
        "wifiConnected": system.get("wifi_connected"), "wifiChannel": system.get("channel"),
        "ethConnected": system.get("eth_connected"), "meshChannel": system.get("mesh_channel"),
        "knownWijks": [_wijk(w) for w in _dicts(wijks.get("wijks"))],
        "activeClients": [_client(n) for n in clients],
    }


def uptime(system: dict) -> dict:
    ms = system.get("uptime_ms")
    if isinstance(ms, bool) or not isinstance(ms, (int, float)):
        return {}
    return {"uptimeSec": ms / 1000}


def restarted(before: dict, now: dict) -> bool:
    old, new = uptime(before).get("uptimeSec"), uptime(now).get("uptimeSec")
    return old is not None and new is not None and new < old
