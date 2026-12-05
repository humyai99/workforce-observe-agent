"""Tests for repetitive routine discovery."""
from __future__ import annotations

import json

from workforce_agent import cli
from workforce_agent.action_source import simulate_weeks
from workforce_agent.routines import discover, format_report, segment


def test_finds_hidden_routines_ranked_by_coverage():
    found = discover(simulate_weeks(weeks=2))
    assert len(found) >= 2
    top = found[0]
    assert any('"Export Excel"' in s for s in top["steps"])
    assert top["replayable"] == "partial"            # includes Excel
    assert top["occurrences"] == 10                  # every workday, detours tolerated
    assert top["per_week"] == 5.0
    leave = next(r for r in found if any('"Approve"' in s for s in r["steps"]))
    assert leave["replayable"] == "full"
    assert leave["occurrences"] == 6 and leave["per_week"] == 3.0
    assert found[0]["coverage"] >= found[1]["coverage"]
    assert top["hours_per_month"] > 0 and top["median_sec"] > 0


def test_no_routine_in_pure_noise():
    acts = [a for a in simulate_weeks(weeks=1)
            if a["element"]["name"] in ("Sort", "Filter", "Bold")]
    assert all(r["length"] >= 3 for r in discover(acts))


def test_segment_on_gap():
    acts = simulate_weeks(weeks=1)
    assert len(segment(acts)) > 5


def test_report_text():
    assert "ครั้ง" in format_report(discover(simulate_weeks(weeks=2)))
    assert "ยังไม่พบ" in format_report([])


def test_cli_routines_export(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("WORKFORCE_AGENT_HOME", str(home))
    (home / "actions").mkdir(parents=True)
    with open(home / "actions" / "actions_2026-11-02.jsonl", "w", encoding="utf-8") as f:
        for a in simulate_weeks(weeks=2):
            f.write(json.dumps(a) + "\n")
    cfg = tmp_path / "c.yaml"
    cfg.write_text("machine_id: PC-R\n")
    assert cli.main(["routines", "--config", str(cfg)]) == 0
    assert "#1" in capsys.readouterr().out
    out = tmp_path / "r.json"
    assert cli.main(["routines", "--config", str(cfg), "--export", "1", "--out", str(out)]) == 0
    spec = json.loads(out.read_text(encoding="utf-8"))
    assert spec["routine"]["occurrences"] == 10
    assert any(a["kind"] == "select" for a in spec["actions"])
