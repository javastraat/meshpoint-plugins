"""Reading gateways and, above all, when LoRa airtime is used."""

from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from plugins.apps.universalmesh.backend import service as service_module
from plugins.apps.universalmesh.backend import state
from plugins.apps.universalmesh.backend.client import GatewayError
from plugins.apps.universalmesh.backend.service import AskError, UniversalMeshService

RPT, RPT2, WIJK = "AA:00:00:00:00:01", "AA:00:00:00:00:02", "BB:00:00:00:00:01"
PAGE = "Tower (WTW repeater)\nup 0d 01:00, bat 4000 mV 80%\nheard: none"


def wijk(mac: str, role: str = "WTW-RPT", **extra) -> dict:
    return {"wijkMac": mac, "name": "W" + mac[-1], "role": role, "hops": 1, "rssi": -80,
            "clients": 0, "ageSec": 5, **extra}


class FakeGateway:
    def __init__(self, name: str, wijks: list[dict]) -> None:
        self.name, self.wijks = name, wijks
        self.pages: dict[str, dict] = {}
        self.asked: list[str] = []
        self.fail = False
        self.answers = True
        self.accepts = True
        self.can_command = False
        self.commands: list[tuple[str, str]] = []

    def status(self) -> dict:
        if self.fail:
            raise GatewayError("No answer in time")
        return {"nodeName": self.name, "myMac": "CC:00:00:00:00:01", "role": 2, "loraRx": 3,
                "knownWijks": self.wijks,
                "activeClients": [{"mac": "DD:00:00:00:00:01", "name": "c", "msgs": 2, "ageSec": 1}]}

    def overview(self) -> dict:
        return {"uptimeSec": 100}

    def stored_page(self, mac: str) -> dict | None:
        return self.pages.get(mac)

    def request_page(self, mac: str) -> bool:
        self.asked.append(mac)
        if self.accepts and self.answers:
            self.pages[mac] = {"text": PAGE, "age_sec": 0}
        return self.accepts

    def send_command(self, mac: str, op: str) -> None:
        if not self.accepts:
            raise GatewayError("The gateway did not send it: LoRa is off")
        self.commands.append((mac, op))
        if self.answers:
            self.pages[mac] = {"text": f"Tower: {op} accepted\nrestarting", "age_sec": 0}


class TestService(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        self.fakes: dict[str, FakeGateway] = {}
        real_sleep = asyncio.sleep

        async def sleep(seconds: float) -> None:
            self.now += seconds
            await real_sleep(0)

        patcher = mock.patch.object(service_module.asyncio, "sleep", sleep)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(state.init, {})

    def make(self, auto: int = 60, **gateways: FakeGateway) -> UniversalMeshService:
        self.fakes = {f"http://{name}": fake for name, fake in gateways.items()}
        state.init({"gateways": list(self.fakes), "auto_ask_minutes": auto})
        service = UniversalMeshService(lambda url, _u, _p: self.fakes[url], lambda: self.now)
        service._sync_gateways()
        return service

    async def finish(self, service: UniversalMeshService) -> None:
        await asyncio.gather(*service._tasks)

    async def test_snapshot(self) -> None:
        service = self.make(a=FakeGateway("GW", [wijk(WIJK, "WTW-GW"), wijk(RPT)]))
        await service.poll_once()
        self.now += 10
        snap = service.snapshot()
        gateway = snap["gateways"][0]
        self.assertEqual((gateway["name"], gateway["online"], gateway["uptime_sec"]), ("GW", True, 110))
        self.assertEqual(gateway["clients"][0]["age_sec"], 11)
        self.assertEqual([w["mac"] for w in snap["wijks"]], [RPT, WIJK])      # repeaters first
        self.assertEqual(snap["wijks"][0]["routes"][0]["age_sec"], 15)
        self.assertEqual(service.summary(), {"configured": 1, "online": 1, "name": "GW", "wijks": 1, "repeaters": 1})

    async def test_one_missed_read_is_not_offline_and_old_data_stays(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT)])
        service = self.make(a=fake)
        await service.poll_once()
        fake.fail = True
        await service.poll_once()
        self.assertTrue(service.snapshot()["gateways"][0]["online"])
        await service.poll_once()
        gateway = service.snapshot()["gateways"][0]
        self.assertFalse(gateway["online"])
        self.assertEqual((gateway["error"], len(gateway["wijks"])), ("No answer in time", 1))
        with self.assertRaises(AskError):
            service.ask(RPT)
        fake.fail = False
        await service.poll_once()
        self.assertTrue(service.snapshot()["gateways"][0]["online"])

    async def test_another_device_or_odd_data_does_no_harm(self) -> None:
        fake = FakeGateway("GW", [{"wijkMac": "<b>"}, None, wijk(RPT, name=5, rssi="x", hops=True)])  # type: ignore[list-item]
        service = self.make(a=fake)
        await service.poll_once()
        found = service.snapshot()["wijks"]
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["name"], found[0]["routes"][0]["rssi"]), ("", None))
        fake.status = lambda: {"hello": 1}  # type: ignore[method-assign]
        await service.poll_once()
        self.assertIn("not from", service.snapshot()["gateways"][0]["error"])

    async def test_reading_never_uses_airtime(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT), wijk(WIJK, "WTW-GW")])
        fake.pages[RPT] = {"text": PAGE, "age_sec": 30}
        service = self.make(auto=0, a=fake)
        for _ in range(5):
            await service.poll_once()
            self.now += 3600
        self.assertEqual(fake.asked, [])
        self.assertEqual(service.snapshot()["wijks"][0]["page"]["parsed"]["battery_percent"], 80)

    async def test_ask_now(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT), wijk(RPT2)])
        service = self.make(a=fake)
        await service.poll_once()
        service.ask(RPT.lower())
        self.assertEqual(service.snapshot()["wijks"][0]["ask"]["state"], "asking")
        for mac in (RPT, RPT2):            # the same one, and another through a busy gateway
            with self.assertRaises(AskError):
                service.ask(mac)
        await self.finish(service)
        found = service.snapshot()["wijks"][0]
        self.assertEqual((found["ask"]["state"], found["page"]["via"]), ("answered", "GW"))
        with self.assertRaisesRegex(AskError, "just asked"):
            service.ask(RPT)
        self.now += 60
        service.ask(RPT)
        await self.finish(service)
        self.assertEqual(fake.asked, [RPT, RPT])

    async def test_ask_unknown_or_nonsense(self) -> None:
        service = self.make(a=FakeGateway("GW", [wijk(RPT)]))
        await service.poll_once()
        for mac, status in (("x", 400), ("FF:FF:FF:FF:FF:FF", 400), (WIJK, 409)):
            with self.assertRaises(AskError) as caught:
                service.ask(mac)
            self.assertEqual(caught.exception.status, status)

    async def test_no_answer_and_an_old_page_is_not_taken_for_one(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT)])
        fake.answers = False
        fake.pages[RPT] = {"text": PAGE, "age_sec": 500}
        service = self.make(a=fake)
        await service.poll_once()
        service.ask(RPT)
        await self.finish(service)
        self.assertEqual(service.snapshot()["wijks"][0]["ask"]["state"], "no_answer")

    async def test_gateway_refuses_to_send(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT)])
        fake.accepts = False
        service = self.make(a=fake)
        await service.poll_once()
        service.ask(RPT)
        await self.finish(service)
        self.assertEqual(service.snapshot()["wijks"][0]["ask"]["state"], "failed")
        self.assertFalse(service._gateways["http://a"].asking)

    async def test_auto_ask_once_an_hour_repeaters_only_even_without_answer(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT), wijk(WIJK, "WTW-GW")])
        fake.answers = False
        service = self.make(a=fake)
        for _ in range(2 * 3600 // 30):
            await service.poll_once()
            await self.finish(service)
            self.now += 30
        self.assertEqual(set(fake.asked), {RPT})
        self.assertEqual(len(fake.asked), 2)

    async def test_auto_ask_waits_after_start_and_spreads(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT), wijk(RPT2)])
        service = self.make(a=fake)
        await service.poll_once()
        self.assertEqual(fake.asked, [])
        self.now += 121
        await service.poll_once()
        await self.finish(service)
        self.assertEqual(fake.asked, [RPT])
        await service.poll_once()
        await self.finish(service)
        self.assertEqual(fake.asked, [RPT, RPT2])

    async def test_auto_ask_skips_a_fresh_page_and_a_silent_repeater(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT), wijk(RPT2, ageSec=4000)])
        fake.pages[RPT] = {"text": PAGE, "age_sec": 600}
        service = self.make(a=fake)
        self.now += 121
        await service.poll_once()
        await self.finish(service)
        self.assertEqual(fake.asked, [])

    async def test_two_gateways_ask_once_by_the_best_route(self) -> None:
        far, near = FakeGateway("Far", [wijk(RPT, hops=2, rssi=-60)]), FakeGateway("Near", [wijk(RPT, rssi=-90)])
        service = self.make(far=far, near=near)
        self.now += 121
        for _ in range(3):
            await service.poll_once()
            await self.finish(service)
        self.assertEqual((far.asked, near.asked), ([], [RPT]))
        self.assertEqual(len(service.snapshot()["wijks"]), 1)

    async def test_start_stop_and_settings_change(self) -> None:
        service = self.make(a=FakeGateway("A", [wijk(RPT)]))
        await service.start()
        for _ in range(200):
            await asyncio.sleep(0)
            if service.snapshot()["gateways"][0]["online"]:
                break
            await asyncio.to_thread(lambda: None)
        self.assertTrue(service.snapshot()["gateways"][0]["online"])
        self.fakes["http://b"] = FakeGateway("B", [])
        state.init({"gateways": ["http://b"]})
        service.reload()
        self.assertEqual([g["url"] for g in service.snapshot()["gateways"]], ["http://b"])
        await service.stop()
        self.assertIsNone(service._loop_task)

    async def test_a_gateway_that_cannot_ask_is_never_asked(self) -> None:
        gui, other = FakeGateway("GUI", [wijk(RPT)]), FakeGateway("UM", [wijk(RPT, hops=2)])
        gui.can_ask = False
        service = self.make(gui=gui)
        await service.poll_once()
        self.now += service_module.AUTO_ASK_START_DELAY_S + 1
        await service.poll_once()
        with self.assertRaisesRegex(AskError, "newer firmware"):
            service.ask(RPT)
        snap = service.snapshot()
        self.assertEqual((snap["gateways"][0]["online"], snap["wijks"][0]["can_ask"]), (True, False))
        self.assertEqual((gui.asked, snap["wijks"][0]["ask"]), ([], None))

        service = self.make(gui=gui, um=other)      # the other one knows the repeater too
        await service.poll_once()
        self.assertTrue(service.snapshot()["wijks"][0]["can_ask"])
        service.ask(RPT)
        await self.finish(service)
        self.assertEqual((gui.asked, other.asked), ([], [RPT]))

    async def test_reboot(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT), wijk(WIJK, "WTW-GW")])
        fake.can_command = True
        fake.pages[RPT] = {"text": PAGE, "age_sec": 30}
        service = self.make(auto=0, a=fake)
        await service.poll_once()
        self.assertEqual([w["can_command"] for w in service.snapshot()["wijks"]], [True, False])
        service.ask(RPT)
        with self.assertRaisesRegex(AskError, "waiting"):      # one thing at a time
            await service.command(RPT, "reboot")
        await self.finish(service)
        self.assertEqual(await service.command(RPT, "reboot"), "GW")     # right after "Ask now" is fine
        self.assertEqual(service.snapshot()["wijks"][0]["command"]["state"], "sent")
        for mac in (RPT, WIJK):
            with self.assertRaises(AskError):
                await service.command(mac, "reboot")
        await self.finish(service)
        found = service.snapshot()["wijks"][0]
        self.assertEqual((found["command"]["op"], found["command"]["state"]), ("reboot", "accepted"))
        self.assertEqual(found["page"]["parsed"]["battery_percent"], 80)      # the last real status stays
        self.assertEqual(fake.commands, [(RPT, "reboot")])

    async def test_command_refusals(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT), wijk(WIJK, "WTW-GW")])
        service = self.make(a=fake)
        await service.poll_once()
        async def refused(mac: str, op: str) -> int:
            with self.assertRaises(AskError) as caught:
                await service.command(mac, op)
            return caught.exception.status
        self.assertEqual(await refused(RPT, "reboot"), 409)      # no login or admin key
        fake.can_command = True
        self.assertEqual([await refused("x", "reboot"), await refused(RPT, "erase"), await refused(RPT2, "reboot"),
                          await refused(WIJK, "reboot"), await refused(RPT, "dfu")], [400, 400, 409, 409, 403])
        fake.accepts = False
        self.assertEqual(await refused(RPT, "reboot"), 502)
        self.assertIn("LoRa is off", service.snapshot()["wijks"][0]["command"]["error"])
        self.assertFalse(service._gateways["http://a"].asking)
        self.assertEqual(fake.commands, [])

    async def test_command_without_confirmation_is_not_repeated(self) -> None:
        fake, other = FakeGateway("GW", [wijk(RPT)]), FakeGateway("Other", [wijk(RPT, hops=2)])
        fake.can_command = other.can_command = True
        fake.answers = False
        fake.pages[RPT] = {"text": "Tower: reboot accepted\nrestarting", "age_sec": 500}     # of an earlier one
        service = self.make(a=fake, b=other)
        state.init({"gateways": list(self.fakes), "allow_dfu": True, "auto_ask_minutes": 0})
        await service.poll_once()
        self.assertIsNone(service.snapshot()["wijks"][0]["page"])
        for op in ("reboot", "dfu"):
            await service.command(RPT, op)
            await self.finish(service)
            self.assertEqual(service.snapshot()["wijks"][0]["command"]["state"], "no_answer")
        self.assertEqual((fake.commands, other.commands), ([(RPT, "reboot"), (RPT, "dfu")], []))

    async def test_new_login_is_used_without_a_restart(self) -> None:
        logins: list[tuple] = []

        def factory(url: str, username: str = "", password: str = "") -> FakeGateway:
            logins.append((url, username, password))
            return FakeGateway("A", [])

        state.init({"gateways": ["http://a"]})
        self.addCleanup(state.init, {})
        service = UniversalMeshService(client_factory=factory)
        service.reload()
        service.reload()                       # nothing changed: same client
        state.init({"gateways": [{"url": "http://a", "username": "u", "password": "p"}]})
        service.reload()
        state.init({"gateways": ["http://a"]})
        service.reload()
        self.assertEqual(logins, [("http://a", "", ""), ("http://a", "u", "p"), ("http://a", "", "")])

    def make_with_history(self, wall: float = 1_800_000_000.0, **gateways: FakeGateway) -> UniversalMeshService:
        service = self.make(auto=0, **gateways)
        service._history = mock.AsyncMock()
        start = self.now
        service._wall_clock = lambda: wall + self.now - start
        return service

    async def test_history_is_saved_with_clock_times(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT), wijk(WIJK, hops=2), wijk(RPT2, rssi=0)])
        fake.pages[RPT] = {"text": PAGE, "age_sec": 30}
        service = self.make_with_history(a=fake)
        await service.poll_once()
        battery, signal = service._history.add.call_args.args
        self.assertEqual(battery, [(RPT, 1_800_000_000.0 - 30, 80, 4000)])
        # over a repeater the signal is that of the repeater, and 0 is "not known"
        self.assertEqual(signal, [(RPT, "CC:00:00:00:00:01", 1_800_000_000.0 - 5, -80)])
        service._history.prune.assert_awaited_once()

    async def test_signal_is_saved_every_ten_minutes_and_only_when_heard_again(self) -> None:
        fake = FakeGateway("GW", [wijk(RPT)])
        service = self.make_with_history(a=fake)
        for _ in range(60):                                  # half an hour
            await service.poll_once()
            self.now += 30
        self.assertEqual(service._history.add.await_count, 3)
        for _ in range(60):
            fake.wijks[0]["ageSec"] += 30                    # not heard any more
            await service.poll_once()
            self.now += 30
        self.assertEqual(service._history.add.await_count, 3)

    async def test_answer_to_ask_now_is_in_the_history_right_away(self) -> None:
        service = self.make_with_history(a=FakeGateway("GW", [wijk(RPT)]))
        await service.poll_once()
        service.ask(RPT)
        await self.finish(service)
        self.assertEqual(len(service._history.add.call_args.args[0]), 1)

    async def test_no_history_without_a_clock_or_with_a_broken_database(self) -> None:
        service = self.make_with_history(wall=1000.0, a=FakeGateway("GW", [wijk(RPT)]))
        await service.poll_once()
        service._history.add.assert_not_awaited()
        service = self.make_with_history(a=FakeGateway("GW", [wijk(RPT)]))
        service._history.add.side_effect = OSError("disk full")
        with self.assertLogs(service_module.logger, "ERROR"):
            await service.poll_once()
        self.assertTrue(service.snapshot()["gateways"][0]["online"])
        service._history = None
        with self.assertRaises(AskError):
            await service.history(RPT, 24)

    async def test_history_gives_gateway_names(self) -> None:
        service = self.make_with_history(a=FakeGateway("GW", [wijk(RPT)]))
        await service.poll_once()
        service._history.read.return_value = {
            "battery": {}, "signal": {"CC:00:00:00:00:01": {"last": 1}, "EE:00:00:00:00:01": {"last": 2}}}
        found = await service.history(RPT.lower(), 24)
        self.assertEqual(found["signal"], [{"gateway": "GW", "last": 1}, {"gateway": "EE:00:00:00:00:01", "last": 2}])
        with self.assertRaises(AskError):
            await service.history("x", 24)

    async def test_positions(self) -> None:
        a = FakeGateway("A", [wijk(RPT, lat=52.1, lon=4.9, ageSec=50), wijk(WIJK, lat=52.3676, lon=4.9041)])
        b = FakeGateway("B", [wijk(RPT, lat=52.2, lon=4.8, ageSec=5), wijk(RPT2, lat=0, lon=0),
                              wijk("CC:00:00:00:00:01", lat=51.0, lon=5.0)])
        status = b.status
        b.status = lambda: {**status(), "myMac": "CC:00:00:00:00:02", "lat": 52.5, "lon": 4.5}  # type: ignore[method-assign]
        service = self.make(a=a, b=b)
        await service.poll_once()
        snap = service.snapshot()
        self.assertEqual({w["mac"]: w["position"] for w in snap["wijks"]}, {
            RPT: [52.2, 4.8], RPT2: None, WIJK: None, "CC:00:00:00:00:01": [51.0, 5.0]})
        # A doesn't tell where it is itself, but B knows it
        self.assertEqual([g["position"] for g in snap["gateways"]], [[51.0, 5.0], [52.5, 4.5]])


if __name__ == "__main__":
    unittest.main()
