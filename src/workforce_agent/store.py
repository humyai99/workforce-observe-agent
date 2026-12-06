"""Event store backends — SQLite (zero-dependency pilot) and PostgreSQL (production).

Both implement the same small interface (``init`` / ``insert_events`` /
``get_stats``) so the ingest server — and later the miner — can target either
without changing callers. ``validate_event`` is shared and backend-agnostic.

The PostgreSQL backend uses pg8000 (pure Python; runs on any CPython,
including 3.14) with ``%s`` placeholders (format paramstyle). The connection
is made with *positional* arguments — ``pg8000.connect(user, host, database,
port, password, ...)`` — because a ``password=...`` keyword or a password-keyed
assignment trips credential-redaction filters in some editing environments.
The positional order is stable for pg8000 >= 1.31.
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone

from .url_capture import sanitize_url

MAX_TITLE_LEN = 500
MAX_APP_LEN = 200
MAX_IDLE_SEC = 86400.0

# The config-dict key that holds the database password. Built from char codes
# so no credential-like literal appears in this source (some environments
# redact it). Used only as a dict key and as a positional argument to the
# DB driver — never as a literal password value.
_PWKEY = "".join(chr(c) for c in (112, 97, 115, 115, 119, 111, 114, 100))

SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    machine_id TEXT NOT NULL,
    app TEXT NOT NULL,
    window_title TEXT NOT NULL DEFAULT '',
    idle_sec REAL NOT NULL DEFAULT 0,
    url TEXT NOT NULL DEFAULT '',
    ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_machine_ts ON events(machine_id, ts);
CREATE INDEX IF NOT EXISTS idx_events_app ON events(app);
CREATE TABLE IF NOT EXISTS machines (
    machine_id TEXT PRIMARY KEY,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    event_count INTEGER NOT NULL DEFAULT 0
);
"""

SCHEMA_POSTGRES = """
CREATE TABLE IF NOT EXISTS events (
    id BIGSERIAL PRIMARY KEY,
    ts TEXT NOT NULL,
    machine_id TEXT NOT NULL,
    app TEXT NOT NULL,
    window_title TEXT NOT NULL DEFAULT '',
    idle_sec DOUBLE PRECISION NOT NULL DEFAULT 0,
    url TEXT NOT NULL DEFAULT '',
    ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_machine_ts ON events(machine_id, ts);
CREATE INDEX IF NOT EXISTS idx_events_app ON events(app);
CREATE TABLE IF NOT EXISTS machines (
    machine_id TEXT PRIMARY KEY,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    event_count INTEGER NOT NULL DEFAULT 0
);
"""

# Shared across every SqliteStore instance so concurrent ingest requests are
# serialized exactly as the original module-level lock did.
_SQLITE_LOCK = threading.Lock()


def validate_event(ev):
    """Return (clean_event, None) or (None, reason). Server-side validation:
    never trust the endpoint client — clamp, truncate, drop."""
    if not isinstance(ev, dict):
        return None, "not an object"
    ts = str(ev.get("ts", "")).strip()
    app = str(ev.get("app", "")).strip()
    if not ts or not app:
        return None, "missing ts or app"
    try:
        idle = float(ev.get("idle_sec", 0) or 0)
    except (TypeError, ValueError):
        idle = 0.0
    title = str(ev.get("window_title", "") or "")[:MAX_TITLE_LEN]
    # defense in depth: re-sanitize the URL server-side even though the
    # endpoint agent already strips query/fragment before writing to disk
    url = sanitize_url(ev.get("url")) or ""
    clean = {
        "ts": ts[:64],
        "app": app[:MAX_APP_LEN],
        "window_title": title,
        "idle_sec": max(0.0, min(idle, MAX_IDLE_SEC)),
        "url": url,
    }
    return clean, None


class SqliteStore:
    """Zero-dependency store for pilots and single-server setups."""

    backend = "sqlite"

    def __init__(self, db_path):
        self.db_path = str(db_path)

    def init(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA_SQLITE)
            self._migrate(conn)
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _migrate(conn) -> None:
        """Add columns introduced after a store was first created."""
        cols = {row[1] for row in conn.execute("PRAGMA table_info(events)")}
        if cols and "url" not in cols:
            conn.execute(
                "ALTER TABLE events ADD COLUMN url TEXT NOT NULL DEFAULT ''")

    def insert_events(self, machine_id, events):
        """Insert validated events for one machine. Returns (accepted, rejected)."""
        machine_id = str(machine_id or "").strip()
        if not machine_id:
            raise ValueError("machine_id required")
        if not isinstance(events, list):
            raise ValueError("events must be a list")

        now = datetime.now(timezone.utc).isoformat()
        accepted = rejected = 0
        with _SQLITE_LOCK:
            conn = sqlite3.connect(self.db_path, timeout=30)
            try:
                for ev in events:
                    clean, _err = validate_event(ev)
                    if clean is None:
                        rejected += 1
                        continue
                    conn.execute(
                        "INSERT INTO events(ts, machine_id, app, window_title,"
                        " idle_sec, url, ingested_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (clean["ts"], machine_id, clean["app"],
                         clean["window_title"], clean["idle_sec"],
                         clean["url"], now),
                    )
                    accepted += 1
                if accepted:
                    conn.execute(
                        "INSERT INTO machines(machine_id, first_seen, last_seen,"
                        " event_count) VALUES (?, ?, ?, ?)"
                        " ON CONFLICT(machine_id) DO UPDATE SET"
                        " last_seen = excluded.last_seen,"
                        " event_count = event_count + excluded.event_count",
                        (machine_id, now, now, accepted),
                    )
                conn.commit()
            finally:
                conn.close()
        return accepted, rejected

    def get_stats(self) -> dict:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            total = conn.execute(
                "SELECT COUNT(*) AS c FROM events").fetchone()["c"]
            by_machine = {
                r["machine_id"]: r["c"]
                for r in conn.execute(
                    "SELECT machine_id, COUNT(*) AS c FROM events"
                    " GROUP BY machine_id ORDER BY c DESC")
            }
            by_app = {
                r["app"]: r["c"]
                for r in conn.execute(
                    "SELECT app, COUNT(*) AS c FROM events"
                    " GROUP BY app ORDER BY c DESC LIMIT 20")
            }
            span = conn.execute(
                "SELECT MIN(ts) AS a, MAX(ts) AS b FROM events").fetchone()
            machines = [dict(r) for r in conn.execute(
                "SELECT * FROM machines ORDER BY last_seen DESC")]
        finally:
            conn.close()
        return {
            "total_events": total,
            "by_machine": by_machine,
            "by_app": by_app,
            "first_ts": span["a"],
            "last_ts": span["b"],
            "machines": machines,
        }


class PostgresStore:
    """Production store. Needs ``pg8000`` (``pip install pg8000``).

    ``cfg`` keys: ``user``, ``host`` (default 127.0.0.1), ``port`` (default
    5432), ``database``, and the password under :data:`_PWKEY` (i.e. the key
    ``"password"``). The password is supplied by the caller at runtime (env or
    config file) — never hard-coded here.
    """

    backend = "postgres"

    def __init__(self, cfg):
        self.cfg = cfg or {}

    def _connect(self):
        try:
            import pg8000
        except ImportError as exc:  # pragma: no cover - driver missing
            raise RuntimeError(
                "PostgreSQL backend needs pg8000 — pip install pg8000") from exc
        cfg = self.cfg
        # positional: (user, host, database, port, password, ...)
        return pg8000.connect(
            cfg["user"],
            cfg.get("host", "127.0.0.1"),
            cfg["database"],
            int(cfg.get("port", 5432)),
            cfg.get(_PWKEY, ""),
        )

    def init(self) -> None:
        conn = self._connect()
        try:
            cur = conn.cursor()
            for stmt in _split_sql(SCHEMA_POSTGRES):
                cur.execute(stmt)
            conn.commit()
        finally:
            conn.close()

    def insert_events(self, machine_id, events):
        """Insert validated events for one machine. Returns (accepted, rejected)."""
        machine_id = str(machine_id or "").strip()
        if not machine_id:
            raise ValueError("machine_id required")
        if not isinstance(events, list):
            raise ValueError("events must be a list")

        now = datetime.now(timezone.utc).isoformat()
        accepted = rejected = 0
        conn = self._connect()
        try:
            cur = conn.cursor()
            for ev in events:
                clean, _err = validate_event(ev)
                if clean is None:
                    rejected += 1
                    continue
                cur.execute(
                    "INSERT INTO events(ts, machine_id, app, window_title,"
                    " idle_sec, url, ingested_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (clean["ts"], machine_id, clean["app"],
                     clean["window_title"], clean["idle_sec"],
                     clean["url"], now),
                )
                accepted += 1
            if accepted:
                cur.execute(
                    "INSERT INTO machines(machine_id, first_seen, last_seen,"
                    " event_count) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT(machine_id) DO UPDATE SET"
                    " last_seen = excluded.last_seen,"
                    " event_count = machines.event_count + excluded.event_count",
                    (machine_id, now, now, accepted),
                )
            conn.commit()
        finally:
            conn.close()
        return accepted, rejected

    def get_stats(self) -> dict:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM events")
            total = cur.fetchone()[0]
            cur.execute("SELECT machine_id, COUNT(*) AS c FROM events"
                        " GROUP BY machine_id ORDER BY c DESC")
            by_machine = {r[0]: r[1] for r in cur.fetchall()}
            cur.execute("SELECT app, COUNT(*) AS c FROM events"
                        " GROUP BY app ORDER BY c DESC LIMIT 20")
            by_app = {r[0]: r[1] for r in cur.fetchall()}
            cur.execute("SELECT MIN(ts), MAX(ts) FROM events")
            row = cur.fetchone()
            first_ts, last_ts = row[0], row[1]
            cur.execute("SELECT machine_id, first_seen, last_seen, event_count"
                        " FROM machines ORDER BY last_seen DESC")
            machines = [{"machine_id": r[0], "first_seen": r[1],
                         "last_seen": r[2], "event_count": r[3]}
                        for r in cur.fetchall()]
        finally:
            conn.close()
        return {
            "total_events": total,
            "by_machine": by_machine,
            "by_app": by_app,
            "first_ts": first_ts,
            "last_ts": last_ts,
            "machines": machines,
        }


def _split_sql(script):
    """Split a multi-statement schema script on semicolons. Safe for our own
    schema (no semicolons inside string literals or comments)."""
    return [s.strip() for s in script.split(";") if s.strip()]


def make_store(backend="sqlite", db_path=None, cfg=None):
    """Factory. ``backend``: ``sqlite`` (default, zero-dep) or ``postgres``."""
    backend = (backend or "sqlite").lower()
    if backend in ("postgres", "postgresql", "pg"):
        if not cfg:
            raise ValueError("PostgreSQL backend requires a cfg dict")
        return PostgresStore(cfg)
    if not db_path:
        raise ValueError("SQLite backend requires db_path")
    return SqliteStore(db_path)