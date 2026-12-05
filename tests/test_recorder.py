"""Tests for auto action recording: privacy, scope, pause, consent, export."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from workforce_agent import cli, runner
from workforce_agent.action_source import SIM_FLOW, MockActionSource
from workforce_agent.consent import ConsentManager
from workforce_agent.recorder import (
    ActionLog, AppScope, PauseControl, actions_to_spec, element_selector,
    sanitize_action, split_sessions,
)


def raw(kind="click", app="chrome.exe", name="Save", ctype="ButtonControl",
        is_pw=False, title="Demo ERP", **extra):
    r = {"kind": kind, "app": app, "window_title": title,
         "element": {"name": name, "control_type": ctype,
                     "automation_id": "", "is_password": is_pw}}
    r.update(extra)
    return r


# ---------------------------------------------------------------- sanitize

def test_password_field_dropped():
    assert sanitize_action(raw("fill", name="Login", ctype="EditControl",
                               is_pw=True)) is None


@pytest.mark.parametrize("name,title", [
    ("Password", "Demo ERP"), ("รหัสผ่าน", "Demo ERP"),
    ("Save", "Enter OTP - Bank"), ("Credit card number", "Checkout"),
])
def test_sensitive_names_dropped(name, title):
    assert sanitize_action(raw(name=name, title=title)) is None


def test_values_never_stored():
    rec = sanitize_action(raw("fill", name="Customer", ctype="EditControl",
                              value="Somchai 081-xxx", text="typed text"))
    assert rec is not None
    dumped = json.dumps(rec)
    assert "Somchai" not in dumped and "typed text" not in dumped
    assert set(rec) <= {"kind", "app", "window_title", "element", "url", "option"}


def test_url_sanitized():
    rec = sanitize_action(raw(url="https://erp.example.com/r?session=abc#x"))
    assert rec["url"] == "https://erp.example.com/r"


def test_unknown_kind_dropped():
    assert sanitize_action(raw(kind="keystroke")) is None


def test_scope_allow_and_deny():
    scope = AppScope(allow_apps=["chrome.exe"], deny_apps=["chrome.exe"])
    assert not scope.allowed("chrome.exe")          # deny wins
    scope = AppScope(allow_apps=["Chrome.exe"])
    assert scope.allowed("chrome.exe")
    assert not scope.allowed("spotify.exe")
    assert sanitize_action(raw(app="spotify.exe"), scope) is None
    assert AppScope().allowed("anything.exe")


# ---------------------------------------------------------------- pause

def test_pause_resume_and_expiry(tmp_path):
    pc = PauseControl(tmp_path)
    assert not pc.is_paused()
    now = datetime.now(timezone.utc)
    pc.pause(15, now=now)
    assert pc.is_paused(now + timedelta(minutes=5))
    assert not pc.is_paused(now + timedelta(minutes=16))   # auto-resume
    pc.pause(None)
    assert pc.is_paused()
    pc.resume()
    assert not pc.is_paused()


def test_corrupt_pause_file_fails_closed(tmp_path):
    (tmp_path / "pause.json").write_text("{not json", encoding="utf-8")
    assert PauseControl(tmp_path).is_paused()


# ---------------------------------------------------------------- consent

def test_action_consent_is_separate(tmp_path):
    cm = ConsentManager(tmp_path)
    cm.grant()
    assert cm.has_consent() and not cm.has_action_consent()
    cm.grant(actions=True)
    assert cm.has_action_consent()
    cm.revoke()
    assert not cm.has_action_consent()


# ---------------------------------------------------------------- export

def _recorded(n=None):
    src = MockActionSource()
    scope = AppScope(["chrome.exe", "excel.exe"])
    t0 = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)
    out = []
    for i in range(n or len(SIM_FLOW)):
        rec = sanitize_action(src.poll()[0], scope)
        if rec:
            rec["ts"] = (t0 + timedelta(seconds=i)).isoformat()
            out.append(rec)
    return out


def test_sim_flow_privacy():
    recs = _recorded()
    names = [r["element"]["name"] for r in recs]
    assert "Password" not in names                 # password dropped
    assert all(r["app"] != "spotify.exe" for r in recs)  # out of scope


def test_selector_mapping():
    assert element_selector({"name": "Sign in", "control_type": "ButtonControl"}) \
        == 'role=button[name="Sign in"]'
    assert element_selector({"name": 'a"b', "control_type": "Weird"}) == '[aria-label="a\\"b"]'
    assert element_selector({"name": "", "control_type": "ButtonControl"}) == ""


def test_actions_to_spec_and_runner_gate(tmp_path):
    spec = actions_to_spec(_recorded(), "PC-REC")
    kinds = [a["kind"] for a in spec["actions"]]
    assert kinds[0] == "navigate"
    assert "fill" in kinds and "select" in kinds and "click" in kinds
    assert spec["needs_review"] is True
    assert any(s["app"] == "excel.exe" for s in spec["skipped"])
    # every navigate URL is clean
    assert all("?" not in a["url"] for a in spec["actions"] if a["kind"] == "navigate")

    registry = str(tmp_path / "registry")
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    # placeholder not replaced -> runner refuses
    assert runner.main(["design", str(path), "--registry", registry]) == 2

    for a in spec["actions"]:
        if a["kind"] == "fill":
            a.pop("text")
            a["credential"] = "erp" + "_" + "user"
    path.write_text(json.dumps(spec), encoding="utf-8")
    assert runner.main(["design", str(path), "--registry", registry]) == 0


def test_split_sessions():
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    acts = [{"ts": (t0 + timedelta(minutes=m)).isoformat()} for m in (0, 1, 2, 40, 41)]
    assert [len(s) for s in split_sessions(acts)] == [3, 2]


def test_action_log_prune(tmp_path):
    log = ActionLog(tmp_path, retention_days=7)
    old = datetime.now(timezone.utc) - timedelta(days=10)
    log.write({"kind": "click"}, now=old)
    log.write({"kind": "click"})
    removed = log.prune()
    assert len(removed) == 1 and len(log.read()) == 1


# ---------------------------------------------------------------- cli

def test_cli_record_flow(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("WORKFORCE_AGENT_HOME", str(tmp_path / "home"))
    cfg = tmp_path / "config.yaml"
    cfg.write_text("machine_id: PC-CLI\nallow_apps: [chrome.exe]\n", encoding="utf-8")

    # no action consent -> refuse
    cli.main(["consent", "--grant"])
    assert cli.main(["record", "--config", str(cfg), "--simulate",
                     "--duration-sec", "0.5"]) == 1

    cli.main(["consent", "--grant", "--with-actions"])
    assert cli.main(["record", "--config", str(cfg), "--simulate",
                     "--sim-interval", "0.01", "--duration-sec", "0.3"]) == 0
    files = list((tmp_path / "home" / "actions").glob("actions_*.jsonl"))
    assert files
    text = files[0].read_text(encoding="utf-8")
    assert "Password" not in text and "excel.exe" not in text

    # paused -> nothing new stored
    before = len(text.splitlines())
    cli.main(["pause"])
    cli.main(["record", "--config", str(cfg), "--simulate",
              "--sim-interval", "0.01", "--duration-sec", "0.2"])
    assert len(files[0].read_text(encoding="utf-8").splitlines()) == before
    cli.main(["resume"])

    out = tmp_path / "spec.json"
    assert cli.main(["export-spec", "--config", str(cfg), "--out", str(out)]) == 0
    spec = json.loads(out.read_text(encoding="utf-8"))
    assert spec["machine_id"] == "PC-CLI" and spec["actions"]


def test_selector_candidates_prefer_id():
    from workforce_agent.recorder import element_selectors
    el = {"name": "Enter Username", "control_type": "EditControl", "automation_id": "userid"}
    assert element_selectors(el) == ['#userid', 'role=textbox[name="Enter Username"]',
                                     '[aria-label="Enter Username"]', '[placeholder="Enter Username"]']
    assert element_selectors({"automation_id": "a:b", "name": ""}) == ['[id="a:b"]']
