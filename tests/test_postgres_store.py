"""Unit tests for the PostgreSQL store backend (no real database needed).

We inject a stub ``pg8000`` module whose ``connect`` returns a fake DB-API
connection, so we can assert on the SQL and parameters ``PostgresStore``
emits. The key things to lock down:

* the ``machines`` upsert is *qualified* (``machines.event_count``) —
  PostgreSQL rejects the unqualified form that SQLite accepts;
* ``%s`` (format) placeholders, not ``?``;
* the driver is called with *positional* args
  ``(user, host, database, port, secret)`` — a ``password=`` keyword trips
  credential-redaction filters in some editing environments;
* validation counts (accepted / rejected) match the SQLite backend.
"""
from __future__ import annotations

import sys
import types

import pytest

from workforce_agent import store


class FakeCursor:
    def __init__(self, log):
        self.log = log

    def execute(self, sql, params=None):
        self.log.append((" ".join(sql.split()), params))

    def fetchone(self):
        return (0, None)

    def fetchall(self):
        return []


class FakeConnection:
    def __init__(self):
        self.log = []
        self.committed = False
        self.closed = False
        self.connect_args = None

    def cursor(self):
        return FakeCursor(self.log)

    def commit(self):
        self.committed = True

    def close(self):
        self.closed = True


@pytest.fixture
def pg(monkeypatch):
    """Inject a stub pg8000 and return the list of connections it made."""
    conns = []

    def fake_connect(*args, **kwargs):
        c = FakeConnection()
        c.connect_args = args
        conns.append(c)
        return c

    stub = types.ModuleType("pg8000")
    stub.connect = fake_connect
    monkeypatch.setitem(sys.modules, "pg8000", stub)
    return conns


def _cfg():
    return {"user": "u", "host": "h", "database": "d", "port": 5432,
            store._PWKEY: "s"}


def test_pg_connect_is_positional(pg):
    st = store.PostgresStore(_cfg())
    st.insert_events("PC-1", [{"ts": "t", "app": "a.exe"}])
    # positional order: (user, host, database, port, secret)
    assert pg[0].connect_args == ("u", "h", "d", 5432, "s")


def test_pg_insert_uses_format_placeholders_and_qualified_upsert(pg):
    st = store.PostgresStore(_cfg())
    events = [
        {"ts": "2026-12-06T00:00:00+00:00", "app": "notepad.exe",
         "window_title": "t", "idle_sec": 0, "url": "https://x.example/p"},
        {"ts": "", "app": "broken"},  # missing ts -> rejected
    ]
    accepted, rejected = st.insert_events("PC-1", events)
    assert (accepted, rejected) == (1, 1)

    conn = pg[0]
    sqls = [s for s, _ in conn.log]
    # event insert uses %s (format), never the sqlite ? placeholder
    ev_insert = [s for s in sqls if "INSERT INTO events" in s][0]
    assert "%s" in ev_insert and "?" not in ev_insert
    # machines upsert must be qualified for PostgreSQL
    upsert = [s for s in sqls if "ON CONFLICT(machine_id)" in s][0]
    assert "machines.event_count + excluded.event_count" in upsert
    assert conn.committed and conn.closed


def test_pg_insert_counts_match_sqlite(pg, tmp_path):
    events = [
        {"ts": "t1", "app": "a.exe"},
        {"ts": "t2", "app": "b.exe"},
        {"app": "no-ts"},          # rejected
        "not-a-dict",              # rejected
    ]
    pg_store = store.PostgresStore(_cfg())
    sq_store = store.SqliteStore(tmp_path / "e.db")
    sq_store.init()
    assert pg_store.insert_events("PC-1", events) == sq_store.insert_events(
        "PC-1", events) == (2, 2)


def test_pg_requires_driver_when_pg8000_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "pg8000", None)  # force ImportError
    st = store.PostgresStore(_cfg())
    with pytest.raises(RuntimeError, match="pg8000"):
        st.insert_events("PC-1", [{"ts": "t", "app": "a.exe"}])


def test_make_store_factory():
    sq = store.make_store("sqlite", db_path="x.db")
    assert isinstance(sq, store.SqliteStore) and sq.backend == "sqlite"
    pg = store.make_store("postgres", cfg=_cfg())
    assert isinstance(pg, store.PostgresStore) and pg.backend == "postgres"
    with pytest.raises(ValueError):
        store.make_store("postgres")  # no cfg
    with pytest.raises(ValueError):
        store.make_store("sqlite")  # no db_path