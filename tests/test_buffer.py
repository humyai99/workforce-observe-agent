"""Tests for the event buffer."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from workforce_agent.buffer import EventBuffer


def _ev(app="excel.exe", title="Budget.xlsx", ts=None):
    return {"ts": ts or "2026-01-01T00:00:00+00:00", "app": app,
            "window_title": title, "idle_sec": 0.0}


def test_write_creates_jsonl(tmp_path):
    buf = EventBuffer(tmp_path, heartbeat_sec=60)
    now = datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc)
    assert buf.write(_ev(), now=now)
    files = list(tmp_path.glob("events_*.jsonl"))
    assert len(files) == 1
    assert files[0].name == "events_2026-01-15.jsonl"
    data = json.loads(files[0].read_text(encoding="utf-8").strip())
    assert data["app"] == "excel.exe"


def test_dedupe_within_heartbeat(tmp_path):
    buf = EventBuffer(tmp_path, heartbeat_sec=60)
    now = datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc)
    assert buf.write(_ev(), now=now)
    # same window within heartbeat -> skipped
    assert not buf.write(_ev(), now=now + timedelta(seconds=30))
    # same window after heartbeat -> written again
    assert buf.write(_ev(), now=now + timedelta(seconds=61))
    lines = next(tmp_path.glob("events_*.jsonl")).read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2


def test_different_window_written_immediately(tmp_path):
    buf = EventBuffer(tmp_path, heartbeat_sec=60)
    now = datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc)
    assert buf.write(_ev(title="A"), now=now)
    assert buf.write(_ev(title="B"), now=now + timedelta(seconds=1))


def test_prune_removes_expired_only(tmp_path):
    buf = EventBuffer(tmp_path, retention_days=30)
    now = datetime(2026, 2, 1, tzinfo=timezone.utc)
    old = tmp_path / "events_2026-01-01.jsonl"   # 31 days old -> remove
    fresh = tmp_path / "events_2026-01-20.jsonl"  # 12 days old -> keep
    old.write_text("", encoding="utf-8")
    fresh.write_text("", encoding="utf-8")
    removed = buf.prune(now=now)
    assert removed == [old]
    assert fresh.exists()
    assert not old.exists()