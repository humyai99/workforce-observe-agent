"""Tests for the employee desktop controller (logic behind the GUI)."""
from __future__ import annotations

import time

from workforce_agent.action_source import MockActionSource
from workforce_agent.config import Config
from workforce_agent.desktop import AgentController, actions_option_text, consent_body
from workforce_agent.mock_collector import MockCollector


def make(tmp_path, **cfg_kw):
    cfg = Config(poll_interval_sec=0.01, heartbeat_sec=0.01, machine_id="PC-T",
                 allow_apps=["chrome.exe", "excel.exe"], record_poll_ms=20, **cfg_kw)
    return AgentController(tmp_path / "home", cfg, MockCollector(seed=1),
                           MockActionSource())


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_texts_mention_rights_and_exclusions():
    body = consent_body(30)
    for word in ("ไม่เก็บ", "รหัสผ่าน", "ถอนความยินยอม", "หยุดชั่วคราว", "30 วัน"):
        assert word in body
    assert "chrome.exe" in actions_option_text(["chrome.exe"])


def test_no_consent_starts_nothing(tmp_path):
    ctl = make(tmp_path)
    assert ctl.state() == "no_consent"
    assert ctl.start() is False
    assert not ctl.running and ctl.data_files() == []


def test_activity_only_without_action_optin(tmp_path):
    ctl = make(tmp_path)
    ctl.grant(actions=False)
    assert ctl.start()
    assert ctl.state() == "recording"
    assert wait_for(lambda: any(p.name.startswith("events_") for p in ctl.data_files()))
    time.sleep(0.2)
    ctl.stop()
    assert not ctl.action_dir.exists()
    assert ctl.state() == "stopped"


def test_actions_recorded_with_optin_and_privacy(tmp_path):
    ctl = make(tmp_path)
    ctl.grant(actions=True)
    ctl.start()
    assert wait_for(lambda: any(p.name.startswith("actions_") for p in ctl.data_files()))
    time.sleep(0.3)
    ctl.stop()
    text = "".join(p.read_text(encoding="utf-8") for p in ctl.data_files()
                   if p.name.startswith("actions_"))
    assert "Password" not in text and "spotify" not in text.lower()
    assert "PC-T" in text


def test_pause_stops_collection(tmp_path):
    ctl = make(tmp_path)
    ctl.grant(actions=True)
    ctl.pause(None)
    ctl.start()
    assert ctl.state() == "paused"
    time.sleep(0.3)
    assert ctl.data_files() == []
    ctl.resume()
    assert wait_for(lambda: ctl.data_files() != [])
    ctl.stop()


def test_revoke_stops_threads(tmp_path):
    ctl = make(tmp_path)
    ctl.grant(actions=True)
    ctl.start()
    assert wait_for(lambda: ctl.data_files() != [])
    ctl.revoke()
    assert not ctl.running and ctl.state() == "no_consent"
    sizes = [p.stat().st_size for p in ctl.data_files()]
    time.sleep(0.2)
    assert [p.stat().st_size for p in ctl.data_files()] == sizes


def test_my_data_summary_and_delete(tmp_path):
    ctl = make(tmp_path)
    ctl.grant(actions=True)
    ctl.start()
    assert wait_for(lambda: len(ctl.data_files()) >= 2)
    time.sleep(0.2)
    ctl.stop()
    summary = ctl.my_data_summary()
    assert "ขั้นตอนการทำงานที่บันทึก" in summary and "chrome.exe" in summary
    assert ctl.delete_my_data() >= 2
    assert ctl.data_files() == []
