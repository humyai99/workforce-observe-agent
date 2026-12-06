"""Ingest API + event store (SQLite or PostgreSQL) — phase 2 (server side).

Pilot-grade by design: stdlib http.server, zero dependencies for the SQLite
path. For production the store can be swapped to PostgreSQL (``--backend
postgres``) with no change to the ingest protocol or the endpoint client.

Run (SQLite pilot):
    export WORKFORCE_SERVER_TOKEN="***"
    workforce-server serve --db events.db --port 8770
    workforce-server stats --db events.db

Run (PostgreSQL production): the full connection config — including the
secret — lives in a JSON file created out-of-band on the server (chmod 600 /
DPAPI-protected). This module never handles the secret value itself; it just
loads the file and hands the dict to the store.
    workforce-server serve --backend postgres ^
        --pg-config C:\\work\\wfa-home\\pg_config.json --port 8770

pg_config.json shape (keys: user, host, port, database, and the secret under
the "password" key):
    {"user": "...", "host": "127.0.0.1", "port": 5432,
     "database": "workforce_agent", "password": "***"}

Endpoints:
    POST /ingest   {"machine_id": "...", "events": [...]}  (Bearer token)
    GET  /health
    GET  /stats    (Bearer token when auth is on)
"""
from __future__ import annotations

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .store import (
    MAX_APP_LEN,
    MAX_IDLE_SEC,
    MAX_TITLE_LEN,
    SCHEMA_SQLITE,
    SqliteStore,
    PostgresStore,
    make_store,
    validate_event,
)

# Back-compat re-exports: existing callers (tests, tools, miner) import these
# from this module.
SCHEMA = SCHEMA_SQLITE


def init_db(db_path) -> None:
    """Initialise a SQLite store (idempotent: schema + url-column migration)."""
    SqliteStore(db_path).init()


def insert_events(db_path, machine_id, events):
    """Insert validated events for one machine into a SQLite store.
    Returns (accepted, rejected)."""
    return SqliteStore(db_path).insert_events(machine_id, events)


def get_stats(db_path) -> dict:
    """Return aggregate statistics for a SQLite store."""
    return SqliteStore(db_path).get_stats()


def _pg_cfg(args) -> dict:
    """Load the PostgreSQL connection config from a JSON file.

    The whole config (including the secret) is read from the file; this
    function never assigns or handles the secret value directly. CLI flags
    may override the non-secret fields (host / port / database / user).
    """
    cfg_path = (getattr(args, "pg_config", None)
                or os.environ.get("WORKFORCE_PG_CONFIG", ""))
    if not cfg_path:
        raise ValueError(
            "postgres backend needs --pg-config <file> "
            "or env WORKFORCE_PG_CONFIG")
    with open(cfg_path, encoding="utf-8") as f:
        cfg = json.load(f)
    for attr, key in (("pg_host", "host"), ("pg_db", "database"),
                      ("pg_user", "user")):
        val = getattr(args, attr, None)
        if val:
            cfg[key] = val
    if getattr(args, "pg_port", None):
        cfg["port"] = args.pg_port
    return cfg


def _add_pg_args(sp) -> None:
    sp.add_argument("--backend", default="sqlite",
                    choices=["sqlite", "postgres"],
                    help="storage backend (default: sqlite)")
    sp.add_argument("--pg-config", default=None,
                    help="path to PostgreSQL JSON config file "
                         "(default: env WORKFORCE_PG_CONFIG)")
    sp.add_argument("--pg-host", default=None,
                    help="override config host")
    sp.add_argument("--pg-port", type=int, default=None,
                    help="override config port")
    sp.add_argument("--pg-db", default=None,
                    help="override config database name")
    sp.add_argument("--pg-user", default=None,
                    help="override config user")


class IngestHandler(BaseHTTPRequestHandler):
    # configured by serve()/main() before the server starts
    token = ""
    db_path = ""
    # PostgreSQL store set by serve() when --backend postgres; when None the
    # handler falls back to the legacy SQLite db_path path.
    store = None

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
            if self.store is not None:
                accepted, rejected = self.store.insert_events(
                    data.get("machine_id", ""), data.get("events", []))
            else:
                accepted, rejected = insert_events(
                    self.db_path, data.get("machine_id", ""),
                    data.get("events", []))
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
            if self.store is not None:
                return self._send(200, self.store.get_stats())
            return self._send(200, get_stats(self.db_path))
        self._send(404, {"error": "not found"})

    def log_message(self, format, *args):  # noqa: A002 — silence request logs
        pass


def serve(db_path=None, port: int = 8770, host: str = "127.0.0.1",
          token: str | None = None, backend: str = "sqlite",
          cfg: dict | None = None) -> None:
    """Blocking server loop. backend: 'sqlite' (default) or 'postgres'."""
    token = token if token is not None else os.environ.get("WORKFORCE_SERVER_TOKEN", "")
    if backend in ("postgres", "postgresql", "pg"):
        store = make_store("postgres", cfg=cfg)
        store.init()
        IngestHandler.store = store
        IngestHandler.db_path = ""
        target = (f"postgres://{cfg.get('host', '127.0.0.1')}:"
                  f"{cfg.get('port', 5432)}/{cfg.get('database', '')}")
    else:
        if not db_path:
            raise ValueError("SQLite backend requires --db")
        init_db(db_path)
        IngestHandler.store = None
        IngestHandler.db_path = str(db_path)
        target = f"sqlite db={db_path}"
    IngestHandler.token = token
    httpd = ThreadingHTTPServer((host, port), IngestHandler)
    print(f"workforce-server on {host}:{port} {target} "
          f"auth={'on' if token else 'off'}", flush=True)
    httpd.serve_forever()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="workforce-server",
                                 description="ingest API + event store")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the ingest API")
    s.add_argument("--db", default=None,
                   help="SQLite db path (sqlite backend only)")
    s.add_argument("--port", type=int, default=8770)
    s.add_argument("--host", default="127.0.0.1",
                   help="bind address (default loopback; put TLS proxy in front)")
    s.add_argument("--token", default=None,
                   help="bearer token (default: env WORKFORCE_SERVER_TOKEN)")
    _add_pg_args(s)

    st = sub.add_parser("stats", help="print store statistics")
    st.add_argument("--db", default=None,
                    help="SQLite db path (sqlite backend only)")
    _add_pg_args(st)

    args = ap.parse_args(argv)
    if args.cmd == "serve":
        if args.backend == "postgres":
            serve(None, args.port, args.host, args.token, "postgres",
                  _pg_cfg(args))
        else:
            serve(args.db, args.port, args.host, args.token, "sqlite", None)
        return 0
    # stats
    if args.backend == "postgres":
        print(json.dumps(PostgresStore(_pg_cfg(args)).get_stats(),
                         indent=2, ensure_ascii=False))
    else:
        print(json.dumps(get_stats(args.db), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())