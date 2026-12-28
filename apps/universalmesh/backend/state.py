"""Settings of the UniversalMesh plugin (``plugins.universalmesh`` in local.yaml).

    plugins:
      universalmesh:
        enabled: true
        poll_interval_s: 30       # how often a gateway is read (network only)
        auto_ask_minutes: 60      # ask repeaters by itself; 0 = never, else 60 or more
        allow_dfu: false          # show the DFU button for repeaters
        gateways:
          - name: Wijk-TechInc    # optional, else the gateway's own name
            url: http://192.168.1.50
            username: admin       # only for a gateway that wants a login for its status
            password: secret

The Settings tab can set all of this too. The password is never sent to the
browser: ``public_dict()`` only gives the username and says that there is one.
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

DEFAULT_POLL_INTERVAL_S = 30
MIN_POLL_INTERVAL_S = 10
MAX_POLL_INTERVAL_S = 3600
DEFAULT_AUTO_ASK_MINUTES = 60
MIN_AUTO_ASK_MINUTES = 60          # every request and answer costs LoRa airtime
MAX_AUTO_ASK_MINUTES = 7 * 24 * 60
MAX_GATEWAYS = 16
MAX_NAME_LEN = 40
MAX_LOGIN_LEN = 64
DEFAULT_USERNAME = "admin"         # the gateway's own default

_gateways: list[dict] = []
_poll_interval_s = DEFAULT_POLL_INTERVAL_S
_auto_ask_minutes = DEFAULT_AUTO_ASK_MINUTES
_allow_dfu = False


def normalize_url(value: object) -> str:
    """``192.168.1.50`` or ``http://host:81/`` -> ``http://host[:port]``.
    Raises ValueError with a readable reason."""
    text = str(value or "").strip()
    if not text:
        raise ValueError("the address is empty")
    if "://" not in text:
        text = "http://" + text
    if any(c.isspace() or ord(c) < 32 for c in text):
        raise ValueError("the address has a space in it")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise ValueError("the address is not valid") from exc
    if parts.scheme not in ("http", "https"):
        raise ValueError("the address must start with http:// or https://")
    if not parts.hostname:
        raise ValueError("the address has no host name")
    if parts.username is not None or parts.password is not None:
        raise ValueError("don't put a login in the address")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("give only the address, without a page after it")
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


def _int(value: object, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def clamp_auto_ask(minutes: int) -> int:
    if minutes <= 0:
        return 0
    return max(MIN_AUTO_ASK_MINUTES, min(MAX_AUTO_ASK_MINUTES, minutes))


def init(config: dict | None) -> None:
    """Seed from ``reg.config``. A wrong entry is skipped with a warning."""
    global _gateways, _poll_interval_s, _auto_ask_minutes, _allow_dfu
    config = config if isinstance(config, dict) else {}
    found: list[dict] = []
    raw = config.get("gateways")
    for entry in raw if isinstance(raw, list) else []:
        if isinstance(entry, str):
            entry = {"url": entry}
        if not isinstance(entry, dict):
            continue
        try:
            url = normalize_url(entry.get("url"))
        except ValueError as exc:
            logger.warning("universalmesh: a gateway in local.yaml is skipped: %s", exc)
            continue
        if any(g["url"] == url for g in found) or len(found) >= MAX_GATEWAYS:
            continue
        gateway = {"name": str(entry.get("name") or "").strip()[:MAX_NAME_LEN], "url": url}
        if entry.get("password"):
            gateway["username"] = str(entry.get("username") or DEFAULT_USERNAME)
            gateway["password"] = str(entry["password"])
        found.append(gateway)
    _gateways = found
    _poll_interval_s = max(MIN_POLL_INTERVAL_S, min(MAX_POLL_INTERVAL_S, _int(
        config.get("poll_interval_s"), DEFAULT_POLL_INTERVAL_S)))
    _auto_ask_minutes = clamp_auto_ask(_int(config.get("auto_ask_minutes"), DEFAULT_AUTO_ASK_MINUTES))
    _allow_dfu = config.get("allow_dfu") is True


def gateways() -> list[dict]:
    return [dict(g) for g in _gateways]


def poll_interval_s() -> int:
    return _poll_interval_s


def auto_ask_minutes() -> int:
    return _auto_ask_minutes


def allow_dfu() -> bool:
    return _allow_dfu


def public_dict() -> dict:
    return {
        "gateways": [
            {"name": g["name"], "url": g["url"], "has_login": bool(g.get("password")),
             "username": g["username"] if g.get("password") else ""}
            for g in _gateways
        ],
        "auto_ask_minutes": _auto_ask_minutes,
        "allow_dfu": _allow_dfu,
        "poll_interval_s": _poll_interval_s,
        "max_gateways": MAX_GATEWAYS,
    }


def update(gateways: list[dict], auto_ask_minutes: int, allow_dfu: bool | None = None) -> None:
    """Save from the Settings tab. Raises ValueError for a wrong entry. ``allow_dfu`` None = keep.
    See ``_login`` for what happens to the username and password."""
    global _gateways, _auto_ask_minutes, _allow_dfu
    if len(gateways) > MAX_GATEWAYS:
        raise ValueError(f"at most {MAX_GATEWAYS} gateways")
    logins = {g["url"]: g for g in _gateways if g.get("password")}
    new: list[dict] = []
    for number, entry in enumerate(gateways, 1):
        try:
            url = normalize_url(entry.get("url"))
        except ValueError as exc:
            raise ValueError(f"Gateway {number}: {exc}") from exc
        if any(g["url"] == url for g in new):
            raise ValueError(f"Gateway {number}: {url} is in the list twice")
        gateway = {"name": str(entry.get("name") or "").strip()[:MAX_NAME_LEN], "url": url}
        try:
            gateway.update(_login(entry, logins.get(url)))
        except ValueError as exc:
            raise ValueError(f"Gateway {number}: {exc}") from exc
        new.append(gateway)
    minutes = clamp_auto_ask(int(auto_ask_minutes))
    dfu = _allow_dfu if allow_dfu is None else bool(allow_dfu)
    # first: a failed save changes nothing
    _persist({"gateways": new, "auto_ask_minutes": minutes, "allow_dfu": dfu})
    _gateways, _auto_ask_minutes, _allow_dfu = new, minutes, dfu


def _login(entry: dict, saved: dict | None) -> dict:
    """The login to keep for one gateway: ``{}`` or a username and password.

    ``saved`` is the gateway that has this address now, if it has a login. An
    empty password keeps the saved one, so the browser never needs to know it.
    A new address has no saved login, so it never gets the one of another
    device. No username in the request (``None``) keeps the saved one too."""
    if entry.get("remove_login"):
        return {}
    given = entry.get("username")
    username = str(given or "").strip()
    password = str(entry.get("password") or "")
    if ":" in username:
        raise ValueError("a username can't have a : in it")
    if password:
        return {"username": username or DEFAULT_USERNAME, "password": password}
    if saved:
        return {"username": saved["username"] if given is None else username or DEFAULT_USERNAME,
                "password": saved["password"]}
    if username:
        raise ValueError("fill in the password too (a new address needs the login again)")
    return {}


def _persist(changes: dict) -> None:
    """Merge into the section as it is on disk now, so that an enable/disable
    from Settings -> Plugins is not undone (same approach as the DAPNET plugin)."""
    import yaml

    from src.config import _get_local_yaml_path, save_section_to_yaml  # noqa: SLF001

    current: dict = {}
    path = _get_local_yaml_path()
    if path.exists():
        with open(path, encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
        section = data.get("plugins")
        saved = section.get("universalmesh") if isinstance(section, dict) else None
        current = dict(saved) if isinstance(saved, dict) else {}
    current.update(changes)
    save_section_to_yaml("plugins", {"universalmesh": current})
