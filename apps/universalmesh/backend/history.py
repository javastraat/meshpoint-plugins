"""History for the graphs, in two tables in Meshpoint's own database.

* ``um_battery``  the battery of a Wijk, one row per status page that came in.
* ``um_signal``   how strong a gateway hears a Wijk over LoRa. Only when it is
  heard directly: over a repeater, the signal is that of the repeater.

This only keeps what the service reads anyway, it never costs LoRa airtime.
Rows have the time of the clock, unlike the rest of the plugin: they must still
make sense after a restart.

``db`` is anything with Meshpoint's DatabaseManager interface.
"""

from __future__ import annotations

KEEP_S = 90 * 86400
MAX_POINTS = 400            # per line in a graph; more are averaged
SAME_PAGE_S = 30            # the same page, read again after a restart, is a second or two off
CLOCK_IS_SET = 1_750_000_000    # a Pi without a clock battery can start in 1970

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS um_battery (mac TEXT NOT NULL, ts REAL NOT NULL, percent INTEGER, "
    "mv INTEGER, PRIMARY KEY (mac, ts))",
    "CREATE TABLE IF NOT EXISTS um_signal (mac TEXT NOT NULL, gateway TEXT NOT NULL, ts REAL NOT NULL, "
    "rssi INTEGER NOT NULL, PRIMARY KEY (mac, gateway, ts))",
)


class History:
    def __init__(self, db) -> None:
        self._db = db

    async def ensure_schema(self) -> None:
        for sql in _SCHEMA:
            await self._db.execute(sql)
        await self._db.commit()

    async def add(self, battery: list[tuple], signal: list[tuple]) -> None:
        """``battery``: (mac, ts, percent, mv). ``signal``: (mac, gateway mac, ts, rssi)."""
        for mac, ts, percent, mv in battery:
            await self._db.execute(
                "INSERT INTO um_battery (mac, ts, percent, mv) SELECT ?, ?, ?, ? WHERE NOT EXISTS "
                "(SELECT 1 FROM um_battery WHERE mac = ? AND ts BETWEEN ? AND ?)",
                (mac, ts, percent, mv, mac, ts - SAME_PAGE_S, ts + SAME_PAGE_S))
        for row in signal:
            await self._db.execute(
                "INSERT OR IGNORE INTO um_signal (mac, gateway, ts, rssi) VALUES (?, ?, ?, ?)", row)
        await self._db.commit()

    async def prune(self, now: float) -> None:
        for table in ("um_battery", "um_signal"):
            await self._db.execute(f"DELETE FROM {table} WHERE ts < ?", (now - KEEP_S,))
        await self._db.commit()

    async def read(self, mac: str, hours: int, now: float) -> dict:
        """One Wijk: the points of the graphs, oldest first, with ages instead of times. Points are averages in a long
        period; ``last`` and ``lowest`` are always values that were really there."""
        period, bucket = (mac, now - hours * 3600, now), hours * 3600 / MAX_POINTS
        where = "WHERE mac = ? AND ts BETWEEN ? AND ?"
        rows = await self._db.fetch_all(
            f"SELECT AVG(ts) AS ts, AVG(percent) AS percent, AVG(mv) AS mv, MIN(percent) AS low FROM um_battery "
            f"{where} GROUP BY CAST(ts / ? AS INTEGER) ORDER BY ts", (*period, bucket))
        last = await self._db.fetch_all(f"SELECT percent, mv FROM um_battery {where} ORDER BY ts DESC LIMIT 1", period)
        battery = {
            "points": [{"age_sec": int(now - r["ts"]), "percent": round(r["percent"]), "mv": round(r["mv"])} for r in rows],
            "last": last[0] if last else None, "lowest": min((r["low"] for r in rows), default=None),
        }
        rows = await self._db.fetch_all(
            f"SELECT gateway, AVG(ts) AS ts, AVG(rssi) AS rssi, MIN(rssi) AS low FROM um_signal "
            f"{where} GROUP BY gateway, CAST(ts / ? AS INTEGER) ORDER BY gateway, ts", (*period, bucket))
        last = await self._db.fetch_all(       # SQLite: with MAX(), rssi is the one of that same row
            f"SELECT gateway, rssi, MAX(ts) AS ts FROM um_signal {where} GROUP BY gateway", period)
        signal = {r["gateway"]: {"points": [], "last": r["rssi"], "lowest": r["rssi"]} for r in last}
        for r in rows:
            line = signal[r["gateway"]]
            line["points"].append({"age_sec": int(now - r["ts"]), "rssi": round(r["rssi"])})
            line["lowest"] = min(line["lowest"], r["low"])
        return {"battery": battery, "signal": signal}
