"""Status pages as the UniversalMesh firmware writes them."""

from __future__ import annotations

import unittest

from plugins.apps.universalmesh.backend.page_parser import parse_page

REPEATER = (
    "Rpt Tower (WTW repeater)\nup 3d 04:05, bat 4012 mV 87%\nrx 120 tx 80 relayed 60\nduty 3%\n"
    "duty-drop 2 fail 1 boot 7 v2.0.0-beta.5\nheard: Wijk-A -80, pd8jo wijk 1 -101"
)
GATEWAY = (
    "Wijk-TechInc\nWTW gateway, up 0d 02:10\nclients 3, Wijks 2, repeaters 1\nmesh rx 10 tx 9\n"
    "LoRa rx 4 tx 5 relayed 1\nduty 0%\nduty-drop 0\nboot 3 heap 150k v2.0.0-beta.5\n"
)


class TestParsePage(unittest.TestCase):
    def test_repeater(self) -> None:
        self.assertEqual(parse_page(REPEATER), {
            "name": "Rpt Tower", "uptime_sec": 3 * 86400 + 4 * 3600 + 5 * 60,
            "battery_mv": 4012, "battery_percent": 87, "lora_rx": 120, "lora_tx": 80, "relayed": 60,
            "duty_percent": 3, "duty_dropped": 2, "tx_failed": 1, "boot_count": 7, "version": "2.0.0-beta.5",
            "heard": [{"name": "Wijk-A", "rssi": -80}, {"name": "pd8jo wijk 1", "rssi": -101}],
        })

    def test_gateway_uses_the_lora_counters_not_the_mesh_ones(self) -> None:
        page = parse_page(GATEWAY)
        self.assertEqual((page["lora_rx"], page["lora_tx"], page["relayed"]), (4, 5, 1))
        self.assertEqual((page["clients"], page["wijks"], page["repeaters"]), (3, 2, 1))
        self.assertEqual((page["uptime_sec"], page["heap_kb"], page["boot_count"]), (7800, 150, 3))
        self.assertNotIn("heard", page)

    def test_no_battery_and_nobody_heard(self) -> None:
        page = parse_page("R (WTW repeater)\nup 0d 00:01, no battery\nheard: none")
        self.assertTrue(page["no_battery"])
        self.assertNotIn("battery_percent", page)
        self.assertEqual(page["heard"], [])

    def test_a_name_that_looks_like_values_is_only_a_name(self) -> None:
        page = parse_page("duty 99% bat 1 mV 1% (WTW repeater)\nduty 3%")
        self.assertEqual(page, {"name": "duty 99% bat 1 mV 1%", "duty_percent": 3})

    def test_cut_off_or_unknown_text_gives_what_is_there(self) -> None:
        self.assertEqual(parse_page("New\nsomething else 5"), {"name": "New"})
        self.assertEqual(parse_page("R (WTW repeater)\nheard: A -80, Wij")["heard"], [{"name": "A", "rssi": -80}])
        self.assertEqual(parse_page(""), {})


if __name__ == "__main__":
    unittest.main()
