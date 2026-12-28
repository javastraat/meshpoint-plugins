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
        self.assertEqual(service.summary(), {"configured": 1, "online": 1, "name": "GW", "wijks": 2})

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


if __name__ == "__main__":
    unittest.main()
