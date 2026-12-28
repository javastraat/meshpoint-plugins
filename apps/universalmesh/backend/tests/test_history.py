"""The history for the graphs, in a real SQLite database."""

from __future__ import annotations

import sqlite3
import unittest

from plugins.apps.universalmesh.backend.history import KEEP_S, MAX_POINTS, History

RPT, GW = "AA:00:00:00:00:01", "CC:00:00:00:00:01"
NOW = 1_800_000_000.0


class FakeDb:
    """The part of Meshpoint's DatabaseManager that is used, on the stdlib."""

    def __init__(self) -> None:
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row

    async def execute(self, sql: str, params: tuple = ()):
        return self.connection.execute(sql, params)

    async def fetch_all(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(r) for r in self.connection.execute(sql, params).fetchall()]

    async def commit(self) -> None:
        self.connection.commit()


class TestHistory(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = FakeDb()
        self.addCleanup(self.db.connection.close)
        self.history = History(self.db)
        await self.history.ensure_schema()
        await self.history.ensure_schema()       # every start does this

    async def test_read_back(self) -> None:
        await self.history.add([(RPT, NOW - 7200, 90, 4100), (RPT, NOW - 3600, 88, 4090)],
                               [(RPT, GW, NOW - 600, -58), ("AA:00:00:00:00:02", GW, NOW - 600, -99)])
        self.assertEqual(await self.history.read(RPT, 24, NOW), {
            "battery": {"points": [{"age_sec": 7200, "percent": 90, "mv": 4100}, {"age_sec": 3600, "percent": 88, "mv": 4090}],
                        "last": {"percent": 88, "mv": 4090}, "lowest": 88},
            "signal": {GW: {"points": [{"age_sec": 600, "rssi": -58}], "last": -58, "lowest": -58}},
        })
        self.assertEqual(await self.history.read(RPT, 1, NOW + 7200), {
            "battery": {"points": [], "last": None, "lowest": None}, "signal": {}})

    async def test_the_same_page_after_a_restart_is_kept_once(self) -> None:
        await self.history.add([(RPT, NOW, 90, 4100)], [(RPT, GW, NOW, -58)])
        await self.history.add([(RPT, NOW + 2, 90, 4100)], [(RPT, GW, NOW, -58)])
        await self.history.add([(RPT, NOW + 60, 89, 4100)], [])
        found = await self.history.read(RPT, 1, NOW + 60)
        self.assertEqual(([b["percent"] for b in found["battery"]["points"]], len(found["signal"][GW]["points"])), ([90, 89], 1))

    async def test_many_points_are_averaged(self) -> None:
        rows = [(RPT, GW, NOW - i * 600, -60 - i % 2 * 10) for i in range(4320)]      # 30 days
        rows[0], rows[2000] = (RPT, GW, NOW, -40), (RPT, GW, NOW - 2000 * 600, -120)
        await self.history.add([], rows)
        found = (await self.history.read(RPT, 720, NOW))["signal"][GW]
        self.assertEqual((found["last"], found["lowest"]), (-40, -120))        # not averaged
        points = found["points"]
        self.assertTrue(MAX_POINTS - 2 <= len(points) <= MAX_POINTS + 1, len(points))
        self.assertTrue(all(-120 < p["rssi"] < -40 for p in points))
        self.assertEqual(points, sorted(points, key=lambda p: -p["age_sec"]))

    async def test_old_rows_go(self) -> None:
        await self.history.add([(RPT, NOW - KEEP_S - 1, 90, 4100), (RPT, NOW, 80, 4000)],
                               [(RPT, GW, NOW - KEEP_S - 1, -58)])
        await self.history.prune(NOW)
        left = [len(await self.db.fetch_all(f"SELECT * FROM {t}")) for t in ("um_battery", "um_signal")]
        self.assertEqual(left, [1, 0])


if __name__ == "__main__":
    unittest.main()
