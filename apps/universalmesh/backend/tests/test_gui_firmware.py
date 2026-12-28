"""A gateway with the UniversalMeshGui firmware, against a small real web server
that behaves like it: 401 without a login, 500 for a page it doesn't have."""

from __future__ import annotations

import base64
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from plugins.apps.universalmesh.backend.client import GatewayClient, GatewayError
from plugins.apps.universalmesh.backend.service import clean_clients, clean_status, clean_wijks

ME, RPT, NODE = "AA:00:00:00:00:01", "AA:00:00:00:00:02", "DD:00:00:00:00:01"
PAGES = {
    "/api/wijks": {
        "mac": ME, "name": "Shack", "cluster": False, "home": "Home", "channels": [], "mqtt": True,
        "mqtt_on": True, "send": True, "clients": 1,
        "lora": {"on": True, "active": True, "mhz": 869.556, "tx": 5, "rx": 7, "rssi": -91,
                 "airtime_s": 3, "budget_s": 360},
        "wijks": [{"mac": RPT, "name": "Roof", "via": RPT, "role": 3, "band": 2, "hops": 1, "clients": 0,
                   "rssi": -88, "lat": 52.1, "lon": 4.9, "age_s": 12}],
    },
    "/api/nodes": {"nodes": [
        {"mac": NODE, "last_seen_seconds_ago": 4, "name": "temp", "proto": 2, "transport": "espnow"},
        {"mac": "DD:00:00:00:00:02", "last_seen_seconds_ago": 9, "transport": "espnow"}]},
    "/api/status": {"uptime_ms": 90500, "wifi_connected": False, "channel": 6, "eth_connected": True,
                    "mesh_channel": 6},
}
LOGIN = "Basic " + base64.b64encode(b"admin:pw").decode()


class _Gui(BaseHTTPRequestHandler):
    seen: list = []
    pages: dict = PAGES
    locked = True
    refusal = (401, b'{"error":"login"}')

    def do_GET(self) -> None:
        self.seen.append(self.path)
        if self.path == "/status" and self.path in self.pages:
            code, body = 200, json.dumps(self.pages[self.path]).encode()
        elif self.headers.get("Authorization") != LOGIN and (self.locked or self.path not in self.pages):
            code, body = self.refusal
        elif self.path in self.pages:
            code, body = 200, json.dumps(self.pages[self.path]).encode()
        else:
            code, body = 500, b""
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


class TestGuiFirmware(unittest.TestCase):
    def setUp(self) -> None:
        _Gui.seen, _Gui.pages, _Gui.locked = [], PAGES, True
        _Gui.refusal = (401, b'{"error":"login"}')
        server = HTTPServer(("127.0.0.1", 0), _Gui)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def test_reads_it_like_a_universalmesh_gateway(self) -> None:
        client = GatewayClient(self.url, "admin", "pw")
        self.assertTrue(client.can_ask)
        raw = client.status()
        self.assertFalse(client.can_ask)
        status = clean_status(raw)
        self.assertEqual((status["nodeName"], status["myMac"], status["loraBand"]), ("Shack", ME, 2))
        self.assertEqual((status["loraTx"], status["loraRx"], status["lastLoRaRssi"]), (5, 7, -91))
        self.assertEqual((status["ethConnected"], status["wifiConnected"], status["meshChannel"]), (True, False, 6))
        self.assertEqual((status["mqttConnected"], status["standaloneCoordinator"]), (True, False))
        self.assertEqual(clean_wijks(raw), [{
            "mac": RPT, "name": "Roof", "role": "WTW-RPT", "next_hop": RPT, "clients": 0, "hops": 1,
            "rssi": -88, "lat": 52.1, "lon": 4.9, "age_sec": 12}])
        self.assertEqual([(c["mac"], c["name"], c["firmware"], c["messages"], c["age_sec"]) for c in clean_clients(raw)],
                         [(NODE, "temp", "UM v2", None, 4), ("DD:00:00:00:00:02", "", "UM v1", None, 9)])
        self.assertEqual(client.overview(), {"uptimeSec": 90.5})
        client.status()
        self.assertEqual(_Gui.seen.count("/status"), 1)      # it remembers which firmware it is

    def test_the_gateway_and_other_wijks_are_not_clients(self) -> None:
        nodes = PAGES["/api/nodes"]["nodes"] + [
            {"mac": ME.lower(), "last_seen_seconds_ago": 9000}, {"mac": RPT, "last_seen_seconds_ago": 9000}]
        _Gui.pages = {**PAGES, "/api/nodes": {"nodes": nodes}}
        raw = GatewayClient(self.url, "admin", "pw").status()
        self.assertEqual([c["mac"] for c in clean_clients(raw)], [NODE, "DD:00:00:00:00:02"])

    def test_newer_firmware_can_ask(self) -> None:
        client = GatewayClient(self.url, "admin", "pw")
        client.status()
        self.assertEqual((client.is_gui, client.can_ask), (True, False))
        _Gui.pages = {**PAGES, "/api/wijks": {**PAGES["/api/wijks"], "pages": True}}   # updated in between
        client.status()
        self.assertEqual((client.is_gui, client.can_ask), (True, True))

    def test_commands_need_an_admin_key_and_a_login(self) -> None:
        _Gui.locked = False
        for key, login, wanted in ((True, ("admin", "pw"), True), (False, ("admin", "pw"), False), (True, (), False)):
            _Gui.pages = {**PAGES, "/api/wijks": {**PAGES["/api/wijks"], "pages": True, "admin": key}}
            client = GatewayClient(self.url, *login)
            client.status()
            self.assertEqual((client.is_gui, client.can_command), (True, wanted))

    def test_open_for_reading_without_a_login(self) -> None:
        _Gui.locked = False
        self.assertEqual(GatewayClient(self.url).status()["nodeName"], "Shack")

    def test_login_problems(self) -> None:
        with self.assertRaisesRegex(GatewayError, "wants a login"):
            GatewayClient(self.url).status()
        _Gui.seen = []
        with self.assertRaisesRegex(GatewayError, "doesn't accept"):
            GatewayClient(self.url, "admin", "wrong").status()
        self.assertEqual(_Gui.seen, ["/status"])             # one wrong try, not two
        _Gui.refusal = (429, b"{}")
        with self.assertRaisesRegex(GatewayError, "Too many"):
            GatewayClient(self.url, "admin", "wrong").status()
        _Gui.refusal = (401, b'{"error":"setup"}')
        with self.assertRaisesRegex(GatewayError, "no password yet"):
            GatewayClient(self.url).status()

    def test_other_firmware_on_it_later(self) -> None:
        client = GatewayClient(self.url, "admin", "pw")
        client.status()
        _Gui.pages = {"/status": {"nodeName": "UM", "myMac": ME}}
        with self.assertRaises(GatewayError):
            client.status()
        self.assertEqual(client.status()["nodeName"], "UM")
        self.assertTrue(client.can_ask)

    def test_neither_firmware(self) -> None:
        _Gui.pages = {}
        with self.assertRaisesRegex(GatewayError, "500"):
            GatewayClient(self.url, "admin", "pw").status()
        _Gui.pages = {**PAGES, "/api/wijks": {"hello": 1}}
        with self.assertRaisesRegex(GatewayError, "not from a UniversalMesh"):
            GatewayClient(self.url, "admin", "pw").status()

    def test_own_position_comes_from_its_settings_once_per_start(self) -> None:
        _Gui.pages = {**PAGES, "/api/settings": {"lat": 52.1, "lon": 4.9}}
        client = GatewayClient(self.url, "admin", "pw")
        for _ in range(3):
            status = clean_status(client.status())
            self.assertEqual((status["lat"], status["lon"]), (52.1, 4.9))
        self.assertEqual(_Gui.seen.count("/api/settings"), 1)
        _Gui.pages = {**_Gui.pages, "/api/status": {"uptime_ms": 1000}, "/api/settings": {"lat": 52.2, "lon": 4.9}}
        self.assertEqual(client.status()["lat"], 52.2)

    def test_no_position_without_a_login_or_with_older_firmware(self) -> None:
        client = GatewayClient(self.url, "admin", "pw")
        client.status()
        self.assertIsNone(clean_status(client.status())["lat"])
        self.assertEqual(_Gui.seen.count("/api/settings"), 1)
        _Gui.seen, _Gui.locked = [], False
        self.assertIsNone(clean_status(GatewayClient(self.url).status())["lat"])
        self.assertNotIn("/api/settings", _Gui.seen)


if __name__ == "__main__":
    unittest.main()
