"""Ingest API + SQLite event store — phase 2 (server side).

Pilot-grade by design: stdlib http.server + SQLite (WAL), zero dependencies.
Production path: TLS via reverse proxy, swap the store for PostgreSQL.

Run:
    export WORKFORCE_SERVER_TOKEN="$(openssl rand -hex 24)"
    workforce-server serve --db events.db --port 8770
    workforce-server stats --db events.db

Endpoints:
    POST /ingest   {"machine_id": "...", "events": [...]}  (Bearer token)
    GET  /health
    GET  /stats    (Bearer token when auth is on)
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .url_capture import sanitize_url

SCHEMA = """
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

MAX_TITLE_LEN = 500
MAX_APP_LEN = 200
MAX_IDLE_SEC = 86400.0
_db_lock = threading.Lock()


def init_db(db_path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    conn.close()


def _migrate(conn) -> None:
    """Add columns introduced after a store was first created."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(events)")}
    if cols and "url" not in cols:
        conn.execute("ALTER TABLE events ADD COLUMN url TEXT NOT NULL DEFAULT ''")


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


def insert_events(db_path, machine_id, events):
    """Insert validated events for one machine. Returns (accepted, rejected)."""
    machine_id = str(machine_id or "").strip()
    if not machine_id:
        raise ValueError("machine_id required")
    if not isinstance(events, list):
        raise ValueError("events must be a list")

    now = datetime.now(timezone.utc).isoformat()
    accepted = rejected = 0
    with _db_lock:
        conn = sqlite3.connect(str(db_path), timeout=30)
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


def get_stats(db_path) -> dict:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        total = conn.execute("SELECT COUNT(*) AS c FROM events").fetchone()["c"]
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
        span = conn.execute("SELECT MIN(ts) AS a, MAX(ts) AS b FROM events").fetchone()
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


class IngestHandler(BaseHTTPRequestHandler):
    # configured by serve()/main() before the server starts
    token = ""
    db_path = ""

    def _send(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        return not self.token or \
            self.headers.get("Authorization") == f"Bearer {self.token}"

    def do_POST(self):
        if self.path.split("?")[0].rstrip("/") != "/ingest":
            return self._send(404, {"error": "not found"})
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        try:
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._send(400, {"error": "invalid JSON"})
        try:
            accepted, rejected = insert_events(
                self.db_path, data.get("machine_id", ""), data.get("events", []))
        except ValueError as exc:
            return self._send(400, {"error": str(exc)})
        self._send(200, {"status": "accepted", "count": accepted,
                         "rejected": rejected})

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/") or "/"
        if path == "/health":
            return self._send(200, {"status": "ok"})
        if path == "/stats":
            if not self._authorized():
                return self._send(401, {"error": "unauthorized"})
            return self._send(200, get_stats(self.db_path))
        self._send(404, {"error": "not found"})

    def log_message(self, format, *args):  # noqa: A002 — silence request logs
        pass


def serve(db_path, port: int = 8770, host: str = "127.0.0.1",
          token: str | None = None) -> None:
    """Blocking server loop."""
    token = token if token is not None else os.environ.get("WORKFORCE_SERVER_TOKEN", "")
    init_db(db_path)
    IngestHandler.token = token
    IngestHandler.db_path = str(db_path)
    httpd = ThreadingHTTPServer((host, port), IngestHandler)
    print(f"workforce-server on {host}:{port} db={db_path} "
          f"auth={'on' if token else 'off'}", flush=True)
    httpd.serve_forever()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="workforce-server",
                                 description="ingest API + SQLite event store")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the ingest API")
    s.add_argument("--db", required=True)
    s.add_argument("--port", type=int, default=8770)
    s.add_argument("--host", default="127.0.0.1",
                   help="bind address (default loopback; put TLS proxy in front)")
    s.add_argument("--token", default=None,
                   help="bearer token (default: env WORKFORCE_SERVER_TOKEN)")

    st = sub.add_parser("stats", help="print store statistics")
    st.add_argument("--db", required=True)

    args = ap.parse_args(argv)
    if args.cmd == "serve":
        serve(args.db, args.port, args.host, args.token)
        return 0
    print(json.dumps(get_stats(args.db), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())