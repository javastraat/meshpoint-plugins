"""The HTTP client against a small real web server."""

from __future__ import annotations

import base64
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from plugins.apps.universalmesh.backend.client import MAX_BYTES, GatewayClient, GatewayError

MAC = "AA:BB:CC:DD:EE:01"


class _Handler(BaseHTTPRequestHandler):
    answer: tuple[int, bytes, dict] = (200, b"{}", {})
    seen: list = []
    cli: str | None = None

    def _reply(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        self.seen.append((self.command, self.path, self.rfile.read(length).decode(),
                          self.headers.get("Authorization")))
        type(self).cli = self.headers.get("X-UM-CLI")
        code, body, headers = self.answer
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    do_GET = do_POST = _reply

    def log_message(self, *_args) -> None:
        pass


class TestClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, args=(0.02,), daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        _Handler.seen = []

    def _answer(self, code: int, body: bytes, **headers: str) -> None:
        _Handler.answer = (code, body, headers)

    def test_requests(self) -> None:
        self._answer(200, b'{"ok":true,"ageSec":4,"text":"hoi"}')
        client = GatewayClient(self.url)
        self.assertTrue(client.request_page(MAC))
        self.assertEqual(client.stored_page(MAC), {"text": "hoi", "age_sec": 4})
        quoted = MAC.replace(":", "%3A")
        self.assertEqual(_Handler.seen, [
            ("POST", "/wijk_page", f"wijkMac={quoted}", None),
            ("GET", f"/wijk_page?wijkMac={quoted}", "", None),
        ])

    def test_command(self) -> None:
        self._answer(200, b'{"ok":true}')
        client = GatewayClient(self.url, "admin", "pw")
        client.send_command(MAC, "reboot")
        self.assertEqual(_Handler.seen[0][:3], ("POST", "/wijk_admin", f"wijkMac={MAC.replace(':', '%3A')}&op=reboot"))
        self.assertEqual(_Handler.cli, "1")
        self._answer(200, b'{"ok":false,"error":"no admin key set (Config)"}')
        with self.assertRaisesRegex(GatewayError, "did not send it: no admin key"):
            client.send_command(MAC, "dfu")
        self.assertEqual((client.can_command, GatewayClient(self.url).can_command), (True, False))   # needs a login

    def test_no_page_yet(self) -> None:
        self._answer(200, b'{"ok":false}')
        self.assertIsNone(GatewayClient(self.url).stored_page(MAC))

    def test_login_is_sent(self) -> None:
        self._answer(200, b"{}")
        GatewayClient(self.url, "admin", "pw").status()
        self.assertEqual(_Handler.seen[0][3], "Basic " + base64.b64encode(b"admin:pw").decode())

    def test_refused_login_has_its_own_message(self) -> None:
        _Handler.answer = (401, b"", {})
        with self.assertRaisesRegex(GatewayError, "wants a login"):
            GatewayClient(self.url).status()
        with self.assertRaisesRegex(GatewayError, "doesn't accept") as caught:
            GatewayClient(self.url, "admin", "geheim").status()
        self.assertNotIn("geheim", str(caught.exception))

    def test_every_failure_is_a_gateway_error(self) -> None:
        cases = {
            "login": (401, b"", {}), "404": (404, b"", {}), "500": (500, b"", {}),
            "302": (302, b"", {"Location": self.url + "/elsewhere"}),
            "not from": (200, b"<html>", {}), "too big": (200, b" " * (MAX_BYTES + 1), {}),
        }
        for text, answer in cases.items():
            with self.subTest(text):
                _Handler.answer = answer
                with self.assertRaisesRegex(GatewayError, text):
                    GatewayClient(self.url).status()
        self._answer(200, b"[1]")
        with self.assertRaises(GatewayError):
            GatewayClient(self.url).status()
        self.assertNotIn("/elsewhere", [s[1] for s in _Handler.seen])

    def test_nobody_there(self) -> None:
        with self.assertRaisesRegex(GatewayError, "connect"):
            GatewayClient("http://127.0.0.1:1").status()


if __name__ == "__main__":
    unittest.main()
