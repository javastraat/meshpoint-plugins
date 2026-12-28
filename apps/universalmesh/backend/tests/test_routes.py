"""Routes: who may do what, and how errors reach the page."""

from __future__ import annotations

import unittest
from unittest import mock

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    _HAS_FASTAPI = True
except (ImportError, RuntimeError):     # RuntimeError: TestClient without httpx
    _HAS_FASTAPI = False


@unittest.skipUnless(_HAS_FASTAPI, "needs fastapi (CI / Pi only)")
class TestRoutes(unittest.TestCase):
    def setUp(self) -> None:
        from src.api.auth.dependencies import require_admin

        from plugins.apps.universalmesh.backend import routes, state

        self.routes, self.state, self.require_admin = routes, state, require_admin
        self.service = mock.Mock()
        self.service.snapshot.return_value = {"gateways": []}
        routes.init_routes(self.service)
        self.app = FastAPI()
        self.app.include_router(routes.router)
        self.app.dependency_overrides[require_admin] = lambda: mock.Mock(subject="test")
        self.http = TestClient(self.app)
        self.addCleanup(state.init, {})
        self.addCleanup(routes.init_routes, None)

    def test_read(self) -> None:
        self.assertEqual(self.http.get("/api/universalmesh/status").json(), {"gateways": []})
        self.routes.init_routes(None)
        self.assertEqual(self.http.get("/api/universalmesh/status").status_code, 503)

    def test_ask(self) -> None:
        from plugins.apps.universalmesh.backend.service import AskError

        self.assertEqual(self.http.post("/api/universalmesh/ask", json={"mac": "x"}).status_code, 202)
        self.service.ask.side_effect = AskError(429, "later")
        answer = self.http.post("/api/universalmesh/ask", json={"mac": "x"})
        self.assertEqual((answer.status_code, answer.json()["detail"]), (429, "later"))

    def test_writes_and_settings_need_admin(self) -> None:
        self.app.dependency_overrides.clear()
        for method, path in (("POST", "ask"), ("PUT", "settings"), ("GET", "settings")):
            answer = self.http.request(method, f"/api/universalmesh/{path}", json={"mac": "x"})
            self.assertIn(answer.status_code, (401, 403, 503), path)
        self.service.ask.assert_not_called()

    def test_settings(self) -> None:
        body = {"gateways": [{"url": "10.0.0.1"}], "auto_ask_minutes": 120}
        with mock.patch.object(self.state, "_persist"):
            answer = self.http.put("/api/universalmesh/settings", json=body)
        self.assertEqual(answer.json()["gateways"][0]["url"], "http://10.0.0.1")
        self.service.reload.assert_called_once()
        body["gateways"][0]["url"] = "ftp://x"
        self.assertEqual(self.http.put("/api/universalmesh/settings", json=body).status_code, 400)
        body["gateways"][0]["url"] = "10.0.0.9"
        with mock.patch.object(self.state, "_persist", side_effect=PermissionError("read-only")):
            self.assertEqual(self.http.put("/api/universalmesh/settings", json=body).status_code, 500)
        self.service.reload.assert_called_once()

    def test_password_goes_in_but_never_out(self) -> None:
        entry = {"url": "10.0.0.1", "username": "u", "password": "geheim"}
        with mock.patch.object(self.state, "_persist"):
            answer = self.http.put("/api/universalmesh/settings",
                                   json={"gateways": [entry], "auto_ask_minutes": 60})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(self.state.gateways()[0]["password"], "geheim")
        for text in (answer.text, self.http.get("/api/universalmesh/settings").text):
            self.assertNotIn("geheim", text)
            self.assertIn('"has_login":true', text)


if __name__ == "__main__":
    unittest.main()
