"""End-to-end test of the simulated run loop + consent gate (any OS)."""
import json

from workforce_agent import cli
from workforce_agent.consent import ConsentManager


def _cfg(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(
        "poll_interval_sec: 0.2\nheartbeat_sec: 1\nretention_days: 30\n"
        "machine_id: LINUX-TEST-01\n",
        encoding="utf-8",
    )
    return str(p)


def test_run_refuses_without_consent(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKFORCE_AGENT_HOME", str(tmp_path))
    rc = cli.main(["run", "--config", _cfg(tmp_path), "--simulate",
                   "--duration-sec", "1"])
    assert rc == 1


def test_simulated_run_writes_events(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKFORCE_AGENT_HOME", str(tmp_path))
    ConsentManager(tmp_path).grant()
    rc = cli.main(["run", "--config", _cfg(tmp_path), "--simulate",
                   "--duration-sec", "2"])
    assert rc == 0
    files = list((tmp_path / "events").glob("events_*.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) >= 3
    ev = json.loads(lines[0])
    assert ev["machine_id"] == "LINUX-TEST-01"
    assert ev["app"] and ev["ts"]


def test_simulated_events_pass_viewer(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("WORKFORCE_AGENT_HOME", str(tmp_path))
    ConsentManager(tmp_path).grant()
    cli.main(["run", "--config", _cfg(tmp_path), "--simulate",
              "--duration-sec", "2"])
    rc = cli.main(["view"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Top apps" in out
    assert "excel.exe" in out or "chrome.exe" in out