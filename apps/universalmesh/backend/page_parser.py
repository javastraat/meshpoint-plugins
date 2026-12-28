"""Turn a Wijk's status page (plain text, sent over LoRa) into values.

A repeater (UniversalMesh ``examples/repeaters/p1_repeater.cpp``):

    Name (WTW repeater)
    up 3d 04:05, bat 4012 mV 87%
    rx 120 tx 80 relayed 60
    duty 3%
    duty-drop 0 fail 1 boot 7 v2.0.0-beta.5
    heard: Wijk-A -80, Wijk-B -101

A gateway or coordinator (``UniversalMesh::buildOwnPage``):

    Name
    WTW gateway, up 0d 02:10
    clients 3, Wijks 2, repeaters 1
    mesh rx 10 tx 9
    LoRa rx 4 tx 5 relayed 1
    duty 0%
    duty-drop 0
    boot 3 heap 150k v2.0.0-beta.5

The text is made for people and can change with any firmware: every value is
looked up by itself, and one that isn't there is left out. The page always has
the original text next to it.
"""

from __future__ import annotations

import re

_UP = re.compile(r"\bup (\d+)d (\d{1,2}):(\d{2})\b")
_BATTERY = re.compile(r"\bbat (\d+) mV (\d{1,3})%")
_HEARD_ITEM = re.compile(r"\s*(.+?) (-?\d{1,3})\s*(?:,|$)")
_NUMBERS = (
    ("duty_percent", re.compile(r"^duty (\d+)%")),
    ("duty_dropped", re.compile(r"\bduty-drop (\d+)\b")),
    ("tx_failed", re.compile(r"\bfail (\d+)\b")),
    ("boot_count", re.compile(r"\bboot (\d+)\b")),
    ("heap_kb", re.compile(r"\bheap (\d+)k\b")),
    ("relayed", re.compile(r"\brelayed (\d+)\b")),
    ("clients", re.compile(r"^clients (\d+)\b")),
    ("wijks", re.compile(r"\bWijks (\d+)\b")),
    ("repeaters", re.compile(r"\brepeaters (\d+)\b")),
)
_LORA = re.compile(r"^(?:LoRa )?rx (\d+) tx (\d+)\b")
_VERSION = re.compile(r"\bv(\d+\.\d+\S*)")
_ACCEPTED = re.compile(r": (reboot|dfu) accepted$")


def accepted_command(text: str) -> str:
    """A repeater confirms a command with a page too: ``Name: reboot accepted``.
    Gives the command, or an empty text for a normal status page."""
    match = _ACCEPTED.search(str(text or "").split("\n")[0].strip())
    return match.group(1) if match else ""


def parse_page(text: str) -> dict:
    lines = [line.strip() for line in str(text or "").split("\n")]
    if not lines or not lines[0]:
        return {}
    out: dict = {"name": re.sub(r" \(WTW repeater\)$", "", lines[0])}
    for line in lines[1:]:              # not the first: a name can hold anything
        if line.startswith("heard:"):
            out["heard"] = _parse_heard(line[len("heard:"):])
            continue
        if match := _UP.search(line):
            days, hours, minutes = (int(x) for x in match.groups())
            out["uptime_sec"] = days * 86400 + hours * 3600 + minutes * 60
        if match := _BATTERY.search(line):
            out["battery_mv"] = int(match.group(1))
            out["battery_percent"] = min(100, int(match.group(2)))
        elif "no battery" in line:
            out["no_battery"] = True
        if match := _LORA.search(line):
            out["lora_rx"], out["lora_tx"] = int(match.group(1)), int(match.group(2))
        for key, pattern in _NUMBERS:
            if match := pattern.search(line):
                out[key] = int(match.group(1))
        if match := _VERSION.search(line):
            out["version"] = match.group(1)
    return out


def _parse_heard(text: str) -> list[dict]:
    if text.strip() in ("", "none"):
        return []
    return [{"name": m.group(1), "rssi": int(m.group(2))} for m in _HEARD_ITEM.finditer(text)]
