"""Phase 2 tests: ingest server + workflow miner.

Runs against a real ThreadingHTTPServer on an ephemeral port (no mocks of
the network stack) and a temp SQLite store.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from workforce_agent import server as srv
from workforce_agent import miner


# ---------------------------------------------------------------- helpers

def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def live_server(tmp_path):
    """Real server on 127.0.0.1 with a random token."""
    import secrets
    db = tmp_path / "events.db"
    token = secrets.token_urlsafe(16)
    port = _free_port()
    srv.init_db(db)
    srv.IngestHandler.token = token
    srv.IngestHandler.db_path = str(db)
    httpd = srv.ThreadingHTTPServer(("127.0.0.1", port), srv.IngestHandler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield {"db": str(db), "port": port, "token": token,
           "url": f"http://127.0.0.1:{port}"}
    httpd.shutdown()
    httpd.server_close()
    srv.IngestHandler.token = ""
    srv.IngestHandler.db_path = ""


def _post(url, token, payload):
    req = urllib.request.Request(
        url + "/ingest", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + token},
        method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read())


def _get(url, token=None):
    headers = {"Authorization": "Bearer " + token} if token else {}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read())


def _mk_events(n, ts0="2026-12-05T08:00:00+00:00", app="excel.exe"):
    from datetime import datetime, timedelta, timezone
    base = datetime.fromisoformat(ts0)
    return [{
        "ts": (base + timedelta(seconds=30 * i)).isoformat(),
        "machine_id": "PC-01",
        "app": app,
        "window_title": f"Sheet{i}.xlsx - Excel",
        "idle_sec": 0.0,
    } for i in range(n)]


# ---------------------------------------------------------------- server

def test_health(live_server):
    status, body = _get(live_server["url"] + "/health")
    assert status == 200 and body == {"status": "ok"}


def test_ingest_requires_token(live_server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _post(live_server["url"], "wrong-token",
              {"machine_id": "PC-01", "events": []})
    assert exc.value.code == 401


def test_ingest_and_stats(live_server):
    events = _mk_events(5)
    status, body = _post(live_server["url"], live_server["token"],
                         {"machine_id": "PC-01", "events": events})
    assert status == 200 and body["count"] == 5

    status, stats = _get(live_server["url"] + "/stats", live_server["token"])
    assert status == 200
    assert stats["total_events"] == 5
    assert stats["by_machine"] == {"PC-01": 5}
    assert stats["by_app"]["excel.exe"] == 5
    assert stats["machines"][0]["event_count"] == 5


def test_ingest_validates_and_truncates(live_server):
    events = _mk_events(3)
    events.append({"ts": "", "app": "x.exe"})                    # missing ts -> rejected
    events.append({"ts": "2026-12-05T09:00:00+00:00"})            # missing app -> rejected
    events.append({"ts": "2026-12-05T09:01:00+00:00", "app": "big.exe",
                   "window_title": "T" * 9999, "idle_sec": -5})   # clamp/truncate
    status, body = _post(live_server["url"], live_server["token"],
                         {"machine_id": "PC-01", "events": events})
    assert body["count"] == 4 and body["rejected"] == 2

    # stored row must be sanitized
    import sqlite3
    conn = sqlite3.connect(live_server["db"])
    row = conn.execute("SELECT window_title, idle_sec FROM events"
                       " WHERE app = 'big.exe'").fetchone()
    conn.close()
    assert len(row[0]) == srv.MAX_TITLE_LEN
    assert row[1] == 0.0


def test_ingest_requires_machine_id(live_server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _post(live_server["url"], live_server["token"],
              {"machine_id": "", "events": []})
    assert exc.value.code == 400


def test_stats_requires_token_when_auth_on(live_server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(live_server["url"] + "/stats")
    assert exc.value.code == 401


def test_ingest_sanitizes_url_server_side(live_server):
    # defense in depth: even a malicious/buggy client cannot store query tokens
    events = _mk_events(3)
    events[0]["url"] = "https://m.corp/FIN?sessionid=***"
    events[1]["url"] = "https://user:***@m.corp/x"
    events[2]["url"] = "file:///C:/secret.xlsx"
    status, body = _post(live_server["url"], live_server["token"],
                         {"machine_id": "PC-01", "events": events})
    assert body["count"] == 3

    import sqlite3
    conn = sqlite3.connect(live_server["db"])
    rows = [r[0] for r in conn.execute(
        "SELECT url FROM events WHERE app = 'excel.exe' ORDER BY id")]
    conn.close()
    assert rows == ["https://m.corp/FIN", "https://m.corp/x", ""]


def test_init_db_migrates_old_schema(tmp_path):
    # a store created before the url column must gain it via _migrate
    db = tmp_path / "old.db"
    import sqlite3
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, ts TEXT NOT NULL,"
                 " machine_id TEXT NOT NULL, app TEXT NOT NULL,"
                 " window_title TEXT NOT NULL DEFAULT '',"
                 " idle_sec REAL NOT NULL DEFAULT 0, ingested_at TEXT NOT NULL)")
    conn.execute("INSERT INTO events(ts, machine_id, app, ingested_at)"
                 " VALUES ('2026-01-01T00:00:00+00:00', 'OLD', 'excel.exe', 'now')")
    conn.commit()
    conn.close()

    srv.init_db(db)  # must not raise and must add the column
    accepted, rejected = srv.insert_events(db, "PC-01", _mk_events(1))
    assert accepted == 1 and rejected == 0
    conn = sqlite3.connect(db)
    total = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    conn.close()
    assert total == 2  # old row survives + new row


# ---------------------------------------------------------------- miner

def _seed_store(tmp_path, events):
    db = tmp_path / "mine.db"
    srv.init_db(db)
    by_machine: dict[str, list] = {}
    for ev in events:
        by_machine.setdefault(ev["machine_id"], []).append(ev)
    for machine_id, evs in by_machine.items():
        srv.insert_events(db, machine_id, evs)
    return str(db)


def test_segment_sessions_splits_on_gap(tmp_path):
    evs = _mk_events(4, ts0="2026-12-05T08:00:00+00:00")
    evs += _mk_events(4, ts0="2026-12-05T14:00:00+00:00", app="outlook.exe")
    sessions = miner.segment_sessions(evs, gap_sec=15 * 60)
    assert len(sessions) == 2
    assert sessions[0][0]["app"] == "excel.exe"
    assert sessions[1][0]["app"] == "outlook.exe"


def test_segment_sessions_single_when_continuous(tmp_path):
    evs = _mk_events(6)  # 30s apart — one session
    assert len(miner.segment_sessions(evs)) == 1


def test_extract_steps_collapses_runs():
    evs = _mk_events(3) + _mk_events(2, app="outlook.exe",
                                     ts0="2026-12-05T09:00:00+00:00")
    steps = miner.extract_steps(evs)
    assert len(steps) == 2
    assert steps[0]["app"] == "excel.exe" and steps[0]["count"] == 3
    assert steps[1]["app"] == "outlook.exe" and steps[1]["count"] == 2
    assert steps[0]["duration_sec"] == 60.0


def test_build_drafts_skips_thin_sessions():
    one = miner.build_drafts("PC-01", [[{"ts": "t", "app": "a.exe",
                                         "window_title": "w", "idle_sec": 0}]])
    assert one == []  # 1 step < MIN_STEPS_FOR_DRAFT


def test_miner_end_to_end(tmp_path):
    # one session, three distinct app runs -> 3 steps -> 1 draft
    evs = (_mk_events(3, ts0="2026-12-05T08:00:00+00:00", app="excel.exe")
           + _mk_events(2, ts0="2026-12-05T08:02:00+00:00", app="outlook.exe")
           + _mk_events(3, ts0="2026-12-05T08:04:00+00:00", app="chrome.exe"))
    db = _seed_store(tmp_path, evs)
    registry = tmp_path / "registry"

    rc = miner.main(["mine", "--db", db, "--registry", str(registry)])
    assert rc == 0

    items = miner.list_workflows(registry)
    assert len(items) == 1
    assert items[0]["status"] == "draft" and items[0]["steps"] == 3

    wf_id = items[0]["id"]
    draft = miner.show_workflow(registry, wf_id)
    assert draft["machine_id"] == "PC-01"
    assert draft["summary"]  # has app chain

    md = (registry / f"{wf_id}.md").read_text(encoding="utf-8")
    assert wf_id in md and "## Steps" in md

    miner.set_status(registry, wf_id, "approved", note="matches reality")
    after = miner.show_workflow(registry, wf_id)
    assert after["status"] == "approved" and after["review_note"] == "matches reality"
    assert (registry / f"{wf_id}.md").read_text(encoding="utf-8").count("approved") >= 1


def test_miner_cli_rejects_bad_status(tmp_path):
    with pytest.raises(ValueError):
        miner.set_status(tmp_path, "wf-x", "maybe")


def test_miner_cli_approve_status_mapping(tmp_path):
    # regression: subcommand 'approve' must set status 'approved' (not 'approve')
    evs = (_mk_events(3, ts0="2026-12-05T08:00:00+00:00", app="excel.exe")
           + _mk_events(2, ts0="2026-12-05T08:02:00+00:00", app="outlook.exe")
           + _mk_events(3, ts0="2026-12-05T08:04:00+00:00", app="chrome.exe"))
    db = _seed_store(tmp_path, evs)
    registry = tmp_path / "registry"
    assert miner.main(["mine", "--db", db, "--registry", str(registry)]) == 0
    wf_id = miner.list_workflows(registry)[0]["id"]

    assert miner.main(["approve", wf_id, "--registry", str(registry),
                       "--note", "ok"]) == 0
    assert miner.show_workflow(registry, wf_id)["status"] == "approved"

    assert miner.main(["reject", wf_id, "--registry", str(registry)]) == 0
    assert miner.show_workflow(registry, wf_id)["status"] == "rejected"


def test_llm_narrative_no_config(tmp_path, monkeypatch):
    monkeypatch.delenv("WORKFORCE_LLM_BASE_URL", raising=False)
    draft = {"steps": [{"order": 1, "app": "a.exe", "titles": {},
                        "count": 1, "duration_sec": 1}]}
    assert miner.llm_narrative(draft) is None  # unconfigured -> graceful None