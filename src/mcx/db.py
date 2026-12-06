"""SQLite store for contacts, messages, adverts, telemetry and audit logs.

Channel secrets and private keys are never written here.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from mcx.radio.base import Channel, Contact

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS contacts (
    public_key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    lat REAL NOT NULL DEFAULT 0,
    lon REAL NOT NULL DEFAULT 0,
    last_advert INTEGER NOT NULL DEFAULT 0,
    out_path_len INTEGER NOT NULL DEFAULT -1,
    out_path TEXT NOT NULL DEFAULT '',
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    on_radio INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS channels (
    idx INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    hash TEXT NOT NULL,
    is_public INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('dm', 'channel')),
    direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    peer TEXT NOT NULL,
    sender TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    sender_ts INTEGER NOT NULL DEFAULT 0,
    at REAL NOT NULL,
    snr REAL,
    rssi REAL,
    path_len INTEGER,
    status TEXT NOT NULL,
    expected_ack TEXT NOT NULL DEFAULT '',
    ai INTEGER NOT NULL DEFAULT 0,
    dedupe TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS messages_peer ON messages(kind, peer, at);
CREATE INDEX IF NOT EXISTS messages_ack ON messages(expected_ack);
CREATE TABLE IF NOT EXISTS adverts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_key TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL DEFAULT '',
    lat REAL NOT NULL DEFAULT 0,
    lon REAL NOT NULL DEFAULT 0,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS adverts_at ON adverts(at);
CREATE TABLE IF NOT EXISTS telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rx_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    snr REAL,
    rssi REAL,
    size INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS airtime (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    seconds REAL NOT NULL,
    source TEXT NOT NULL,
    what TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    action TEXT NOT NULL,
    peer TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS radio_stats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    payload TEXT NOT NULL
);
"""

RX_LOG_KEEP = 20000
STATS_KEEP = 20000


class Store:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
        )

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _rows(cur: sqlite3.Cursor) -> list[dict[str, Any]]:
        return [dict(r) for r in cur.fetchall()]

    # -- contacts ----------------------------------------------------------
    def sync_contacts(self, contacts: Iterable[Contact], now: float | None = None) -> None:
        now = now or time.time()
        keys = []
        with self.conn:
            for c in contacts:
                keys.append(c.public_key)
                self.conn.execute(
                    """INSERT INTO contacts(public_key, name, type, lat, lon, last_advert, out_path_len,
                                            out_path, first_seen, last_seen, on_radio)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                       ON CONFLICT(public_key) DO UPDATE SET
                         name=excluded.name, type=excluded.type, lat=excluded.lat, lon=excluded.lon,
                         last_advert=excluded.last_advert, out_path_len=excluded.out_path_len,
                         out_path=excluded.out_path, last_seen=excluded.last_seen, on_radio=1""",
                    (
                        c.public_key,
                        c.name,
                        c.type.value,
                        c.lat,
                        c.lon,
                        c.last_advert,
                        c.out_path_len,
                        c.out_path,
                        now,
                        now,
                    ),
                )
            placeholders = ",".join("?" for _ in keys)
            if keys:
                self.conn.execute(
                    f"UPDATE contacts SET on_radio=0 WHERE public_key NOT IN ({placeholders})",  # noqa: S608
                    keys,
                )
            else:
                self.conn.execute("UPDATE contacts SET on_radio=0")

    def contacts(self) -> list[dict[str, Any]]:
        return self._rows(self.conn.execute("SELECT * FROM contacts ORDER BY last_advert DESC, name"))

    def contact_by_prefix(self, prefix: str) -> dict[str, Any] | None:
        prefix = prefix.lower()
        rows = self._rows(
            self.conn.execute("SELECT * FROM contacts WHERE public_key LIKE ? || '%'", (prefix,))
        )
        return rows[0] if len(rows) == 1 else None

    def contact_by_name(self, name: str) -> dict[str, Any] | None:
        rows = self._rows(self.conn.execute("SELECT * FROM contacts WHERE name = ?", (name,)))
        return rows[0] if len(rows) == 1 else None

    # -- channels ------------------------------------------------------------
    def sync_channels(self, channels: Iterable[Channel]) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM channels")
            for ch in channels:
                self.conn.execute(
                    "INSERT INTO channels(idx, name, hash, is_public) VALUES (?, ?, ?, ?)",
                    (ch.index, ch.name, ch.hash, int(ch.is_public)),
                )

    def channels(self) -> list[dict[str, Any]]:
        rows = self._rows(self.conn.execute("SELECT * FROM channels ORDER BY idx"))
        for r in rows:
            r["is_public"] = bool(r["is_public"])
        return rows

    def channel(self, idx: int) -> dict[str, Any] | None:
        rows = [r for r in self.channels() if r["idx"] == idx]
        return rows[0] if rows else None

    # -- messages ----------------------------------------------------------
    def add_message(self, **m: Any) -> int | None:
        m.setdefault("at", time.time())
        cols = ",".join(m)
        marks = ",".join("?" for _ in m)
        cur = self.conn.execute(
            f"INSERT OR IGNORE INTO messages({cols}) VALUES ({marks})",  # noqa: S608 - keys are code-defined
            tuple(m.values()),
        )
        return cur.lastrowid if cur.rowcount else None

    def set_message_status(self, msg_id: int, status: str, expected_ack: str | None = None) -> None:
        if expected_ack is None:
            self.conn.execute("UPDATE messages SET status=? WHERE id=?", (status, msg_id))
        else:
            self.conn.execute(
                "UPDATE messages SET status=?, expected_ack=? WHERE id=?", (status, expected_ack, msg_id)
            )

    def ack(self, expected_ack: str) -> int | None:
        row = self.conn.execute(
            "SELECT id FROM messages WHERE expected_ack=? AND direction='out' ORDER BY id DESC LIMIT 1",
            (expected_ack,),
        ).fetchone()
        if row is None:
            return None
        self.conn.execute("UPDATE messages SET status='acked' WHERE id=?", (row["id"],))
        return int(row["id"])

    def message(self, msg_id: int) -> dict[str, Any] | None:
        rows = self._rows(self.conn.execute("SELECT * FROM messages WHERE id=?", (msg_id,)))
        return rows[0] if rows else None

    def messages(
        self, kind: str, peer: str, limit: int = 200, before_id: int | None = None
    ) -> list[dict[str, Any]]:
        q = "SELECT * FROM messages WHERE kind=? AND peer=?"
        args: list[Any] = [kind, peer]
        if before_id is not None:
            q += " AND id < ?"
            args.append(before_id)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return list(reversed(self._rows(self.conn.execute(q, args))))

    def conversations(self) -> list[dict[str, Any]]:
        return self._rows(
            self.conn.execute(
                """SELECT kind, peer, MAX(id) AS last_id, MAX(at) AS last_at, COUNT(*) AS count,
                          SUM(CASE WHEN direction='in' THEN 1 ELSE 0 END) AS inbound
                   FROM messages GROUP BY kind, peer ORDER BY last_at DESC"""
            )
        )

    def recent_inbound(self, since: float) -> list[dict[str, Any]]:
        return self._rows(
            self.conn.execute("SELECT * FROM messages WHERE direction='in' AND at >= ? ORDER BY id", (since,))
        )

    # -- adverts, telemetry, logs -------------------------------------------
    def add_advert(self, public_key: str, name: str, type_: str, lat: float, lon: float) -> None:
        self.conn.execute(
            "INSERT INTO adverts(public_key, name, type, lat, lon, at) VALUES (?, ?, ?, ?, ?, ?)",
            (public_key, name, type_, lat, lon, time.time()),
        )

    def adverts(self, limit: int = 200) -> list[dict[str, Any]]:
        return self._rows(self.conn.execute("SELECT * FROM adverts ORDER BY id DESC LIMIT ?", (limit,)))

    def add_telemetry(self, public_key: str, kind: str, payload: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO telemetry(public_key, kind, payload, at) VALUES (?, ?, ?, ?)",
            (public_key, kind, json.dumps(payload, default=str), time.time()),
        )

    def telemetry(self, public_key: str, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._rows(
            self.conn.execute(
                "SELECT * FROM telemetry WHERE public_key=? ORDER BY id DESC LIMIT ?", (public_key, limit)
            )
        )
        for r in rows:
            r["payload"] = json.loads(r["payload"])
        return rows

    def add_rx(self, snr: float | None, rssi: float | None, size: int) -> None:
        self.conn.execute(
            "INSERT INTO rx_log(at, snr, rssi, size) VALUES (?, ?, ?, ?)", (time.time(), snr, rssi, size)
        )
        self.conn.execute("DELETE FROM rx_log WHERE id <= (SELECT MAX(id) FROM rx_log) - ?", (RX_LOG_KEEP,))

    def rx_summary(self, since: float) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT COUNT(*) AS packets, AVG(snr) AS avg_snr, AVG(rssi) AS avg_rssi "
            "FROM rx_log WHERE at >= ?",
            (since,),
        ).fetchone()
        return dict(row)

    def add_airtime(self, seconds: float, source: str, what: str) -> None:
        self.conn.execute(
            "INSERT INTO airtime(at, seconds, source, what) VALUES (?, ?, ?, ?)",
            (time.time(), seconds, source, what),
        )

    def audit(self, action: str, outcome: str, peer: str = "", detail: str = "") -> None:
        self.conn.execute(
            "INSERT INTO ai_audit(at, action, peer, outcome, detail) VALUES (?, ?, ?, ?, ?)",
            (time.time(), action, peer, outcome, detail[:500]),
        )

    def audits(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._rows(self.conn.execute("SELECT * FROM ai_audit ORDER BY id DESC LIMIT ?", (limit,)))

    def add_stats(self, payload: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO radio_stats(at, payload) VALUES (?, ?)",
            (time.time(), json.dumps(payload, default=str)),
        )
        self.conn.execute(
            "DELETE FROM radio_stats WHERE id <= (SELECT MAX(id) FROM radio_stats) - ?", (STATS_KEEP,)
        )

    def stats_history(self, since: float) -> list[dict[str, Any]]:
        rows = self._rows(
            self.conn.execute("SELECT at, payload FROM radio_stats WHERE at >= ? ORDER BY id", (since,))
        )
        for r in rows:
            r["payload"] = json.loads(r["payload"])
        return rows
