"""Settings: address checks, limits, and the login that stays on the server."""

from __future__ import annotations

import unittest
from unittest import mock

from plugins.apps.universalmesh.backend import state


class TestState(unittest.TestCase):
    def tearDown(self) -> None:
        state.init({})

    def test_addresses(self) -> None:
        for given, wanted in {
            "192.168.1.5": "http://192.168.1.5", " http://wijk.local/ ": "http://wijk.local",
            "wijk.local:8080": "http://wijk.local:8080", "https://[fd00::1]:81": "https://[fd00::1]:81",
        }.items():
            self.assertEqual(state.normalize_url(given), wanted)
        for wrong in ("", None, "ftp://x", "http://", "http://a:b@x", "http://x/status", "http://x/?a=1",
                      "http://x:99999", "a b", "file:///etc/passwd", "http://x\r\nHost: y"):
            with self.subTest(wrong), self.assertRaises(ValueError):
                state.normalize_url(wrong)

    def test_init_survives_a_wrong_config(self) -> None:
        for config in (None, [], {"gateways": "x"}, {"gateways": [None, 3, {}, {"url": "ftp://x"}]},
                       {"poll_interval_s": "often", "auto_ask_minutes": None}):
            state.init(config)  # type: ignore[arg-type]
            self.assertEqual(state.gateways(), [])
        self.assertEqual((state.poll_interval_s(), state.auto_ask_minutes()), (30, 60))

    def test_limits_protect_the_gateway_and_the_airtime(self) -> None:
        state.init({"poll_interval_s": 1, "auto_ask_minutes": 5})
        self.assertEqual((state.poll_interval_s(), state.auto_ask_minutes()), (10, 60))
        state.init({"auto_ask_minutes": 0})
        self.assertEqual(state.auto_ask_minutes(), 0)

    def test_login_is_never_public_and_does_not_move_to_a_new_address(self) -> None:
        state.init({"gateways": [{"url": "10.0.0.1", "username": "u", "password": "geheim"}]})
        self.assertNotIn("geheim", str(state.public_dict()))
        self.assertTrue(state.public_dict()["gateways"][0]["has_login"])
        with mock.patch.object(state, "_persist") as persist:
            state.update([{"url": "10.0.0.1", "name": "A"}, {"url": "10.0.0.2"}], 120)
        first, second = state.gateways()
        self.assertEqual(first["password"], "geheim")
        self.assertNotIn("password", second)
        self.assertEqual(persist.call_args.args[0]["auto_ask_minutes"], 120)

    def test_login_from_the_settings_tab(self) -> None:
        def save(**entry) -> dict:
            with mock.patch.object(state, "_persist") as persist:
                state.update([{"url": "10.0.0.1", **entry}], 60)
            self.assertEqual(persist.call_args.args[0]["gateways"], state.gateways())
            gateway = state.gateways()[0]
            return {k: gateway[k] for k in ("username", "password") if k in gateway}

        state.init({"gateways": ["10.0.0.1"]})
        self.assertEqual(save(username="", password=""), {})
        self.assertEqual(save(username="", password=" p w "), {"username": "admin", "password": " p w "})
        self.assertEqual(save(username="u", password="geheim"), {"username": "u", "password": "geheim"})
        self.assertEqual(save(username="u", password=""), {"username": "u", "password": "geheim"})
        self.assertEqual(save(username="", password=""), {"username": "admin", "password": "geheim"})
        public = state.public_dict()["gateways"][0]
        self.assertEqual((public["has_login"], public["username"]), (True, "admin"))
        self.assertNotIn("geheim", str(public))
        self.assertEqual(save(username="", password="", remove_login=True), {})
        self.assertEqual(state.public_dict()["gateways"][0]["has_login"], False)

    def test_dfu_is_off_until_switched_on(self) -> None:
        for value in (None, "yes", 1, "false"):
            state.init({"allow_dfu": value})
            self.assertFalse(state.allow_dfu())
        with mock.patch.object(state, "_persist") as persist:
            state.update([], 60, True)
            state.update([], 60)                 # not given: keep
        self.assertTrue(state.allow_dfu() and persist.call_args.args[0]["allow_dfu"])
        self.assertTrue(state.public_dict()["allow_dfu"])

    def test_a_new_address_needs_the_login_again(self) -> None:
        state.init({"gateways": [{"url": "10.0.0.1", "username": "u", "password": "geheim"}]})
        with mock.patch.object(state, "_persist") as persist:
            with self.assertRaisesRegex(ValueError, "Gateway 1: fill in the password"):
                state.update([{"url": "10.0.0.2", "username": "u", "password": ""}], 60)
            with self.assertRaisesRegex(ValueError, "username"):
                state.update([{"url": "10.0.0.1", "username": "a:b", "password": "x"}], 60)
            persist.assert_not_called()
        self.assertEqual(state.gateways()[0]["password"], "geheim")

    def test_wrong_or_failed_save_changes_nothing(self) -> None:
        state.init({"gateways": ["10.0.0.1"]})
        with mock.patch.object(state, "_persist") as persist:
            for entries in ([{"url": "x y"}], [{"url": "a"}, {"url": "http://a/"}]):
                with self.assertRaises(ValueError):
                    state.update(entries, 60)
            persist.assert_not_called()
        with mock.patch.object(state, "_persist", side_effect=PermissionError), self.assertRaises(OSError):
            state.update([{"url": "b"}], 0)
        self.assertEqual([g["url"] for g in state.gateways()], ["http://10.0.0.1"])
        self.assertEqual(state.auto_ask_minutes(), 60)


if __name__ == "__main__":
    unittest.main()
