"""Tests for the viewer summarizer."""
import json

from workforce_agent.viewer import format_report, summarize


def _write(tmp_path, events):
    p = tmp_path / "events_2026-01-15.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return p


def test_summarize_counts_and_report(tmp_path):
    p = _write(tmp_path, [
        {"ts": "2026-01-15T01:00:00+00:00", "app": "excel.exe",
         "window_title": "Budget.xlsx", "idle_sec": 0},
        {"ts": "2026-01-15T01:00:05+00:00", "app": "excel.exe",
         "window_title": "Budget.xlsx", "idle_sec": 400},
        {"ts": "2026-01-15T02:00:00+00:00", "app": "chrome.exe",
         "window_title": "Mango ERP", "idle_sec": 10},
    ])
    s = summarize([p])
    assert s["total_events"] == 3
    assert s["top_apps"][0] == ("excel.exe", 2)
    assert s["idle_over_5min"] == 1
    assert s["first_ts"] == "2026-01-15T01:00:00+00:00"
    report = format_report(s)
    assert "excel.exe" in report
    assert "chrome.exe" in report
    assert "idle > 5 min" in report