"""Tests for Robidium-style routine discovery in the miner.

Method reference: Leno et al., "Discovering Executable Routine Specifications
from User Interaction Logs" (arXiv:2106.13446) — frequent sequences become
automation candidates, scored for automatability, aggregated into a
non-redundant set. These tests pin the adaptation's behaviour on synthetic
sessions (metadata-only events, no screen capture).
"""
from __future__ import annotations

import json

from workforce_agent import miner
from workforce_agent.miner import _contains, discover_routines


def _ev(app: str, minute: int) -> dict:
    return {"ts": f"2026-12-05T08:{minute:02d}:00", "app": app,
            "window_title": "", "idle_sec": 0, "url": ""}


def _session(apps: list[str]) -> list[dict]:
    return [_ev(a, i) for i, a in enumerate(apps)]


ROUTINE = ["excel.exe", "chrome.exe", "outlook.exe", "chrome.exe", "excel.exe"]
GAPPED = ["excel.exe", "chrome.exe", "vscode.exe", "outlook.exe",
          "chrome.exe", "excel.exe"]


def test_discovers_repeated_routine():
    sessions = [_session(ROUTINE) for _ in range(4)]
    sessions.append(_session(["notepad.exe", "cmd.exe", "calc.exe",
                              "mspaint.exe", "winword.exe"]))
    routines = discover_routines(sessions, min_support=3, min_len=3)
    assert routines
    top = routines[0]
    assert top["tokens"] == ROUTINE
    assert top["support"] == 4
    assert top["stability"] == 1.0
    assert top["score"] > 50
    assert top["rank"] == 1


def test_min_support_filters_singletons():
    sessions = [_session(ROUTINE), _session(ROUTINE),
                _session(["a.exe", "b.exe", "c.exe"])]
    assert discover_routines(sessions, min_support=3, min_len=3) == []


def test_gap_tolerant_matching_lowers_stability():
    sessions = ([_session(ROUTINE), _session(ROUTINE)]
                + [_session(GAPPED), _session(GAPPED)])
    routines = discover_routines(sessions, min_support=3, min_len=3,
                                 gap_tol=1)
    top = routines[0]
    assert top["tokens"] == ROUTINE
    assert top["exact"] == 2
    assert top["gapped"] == 2
    assert top["stability"] == 0.5


def test_gap_tol_zero_breaks_gapped_matches():
    # two DIFFERENT filler apps, so the full 6-token sequences are singletons
    # and only the interrupted ROUTINE gram can reach min_support
    gapped_a = ["excel.exe", "chrome.exe", "vscode.exe", "outlook.exe",
                "chrome.exe", "excel.exe"]
    gapped_b = ["excel.exe", "chrome.exe", "calc.exe", "outlook.exe",
                "chrome.exe", "excel.exe"]
    sessions = ([_session(ROUTINE), _session(ROUTINE)]
                + [_session(gapped_a), _session(gapped_b)])
    routines = discover_routines(sessions, min_support=2, min_len=3,
                                 gap_tol=0)
    # the interrupted ROUTINE must still be a candidate — but with support
    # counting ONLY the two exact sessions (gap_tol=0 rejects the rest)
    hits = [r for r in routines if r["tokens"] == ROUTINE]
    assert hits, [r["pattern"] for r in routines]
    assert hits[0]["support"] == 2
    assert hits[0]["gapped"] == 0


def test_aggregation_drops_redundant_subsequences():
    sessions = [_session(ROUTINE) for _ in range(3)]
    routines = discover_routines(sessions, min_support=2, min_len=2,
                                 max_len=8)
    assert routines
    for a in routines:
        for b in routines:
            if a["rank"] != b["rank"]:
                # no kept candidate may be contained in another kept one
                assert not _contains(tuple(b["tokens"]), tuple(a["tokens"]))


def test_no_sessions_returns_empty():
    assert discover_routines([], min_support=2, min_len=3) == []


def test_routines_cli(tmp_path):
    from workforce_agent import server as srv
    db = tmp_path / "events.db"
    srv.init_db(db)
    # three sessions, 30-minute gaps (> default 15-minute session gap),
    # each repeating the same 4-app routine
    events = []
    base = 0
    for _ in range(3):
        for i, app in enumerate(ROUTINE[:4]):
            minute = base + i
            events.append({
                "ts": f"2026-12-05T{8 + minute // 60:02d}:{minute % 60:02d}:00",
                "app": app, "window_title": "", "idle_sec": 0, "url": ""})
        base += 30
    accepted, rejected = srv.insert_events(db, "PC-CLI", events)
    assert accepted == 12 and rejected == 0

    out_json = tmp_path / "routines.json"
    rc = miner.main(["routines", "--db", str(db), "--min-support", "3",
                     "--min-len", "3", "--json", str(out_json)])
    assert rc == 0
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data
    assert data[0]["support"] == 3
    assert data[0]["machine_id"] == "PC-CLI"