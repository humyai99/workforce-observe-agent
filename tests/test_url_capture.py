"""Phase 1.5 tests: browser URL capture (sanitize + capture + integration).

The UIA part is Windows-only and guarded; everything else (sanitization,
config, cli integration, mock collector) is fully testable on any OS.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from workforce_agent import url_capture as uc


# ---------------------------------------------------------------- sanitize

@pytest.mark.parametrize("raw,expected", [
    ("https://erp.example.com/FIN/dashboard", "https://erp.example.com/FIN/dashboard"),
    # query + fragment always stripped (session tokens live there)
    ("https://app.corp/report?sessionid=***#section", "https://app.corp/report"),
    # userinfo stripped
    ("https://user:***@intranet.corp/page", "https://intranet.corp/page"),
    # scheme-less host gets https://
    ("erp.example.com/FIN", "https://erp.example.com/FIN"),
    # case normalization
    ("https://APP.Corp/Path", "https://app.corp/Path"),
    # localhost allowed
    ("http://localhost:8080/dev", "http://localhost:8080/dev"),
    # long path truncated (path[:160] includes the leading slash)
    ("https://x.corp/" + "a" * 400, "https://x.corp/" + "a" * 159),
])
def test_sanitize_url_ok(raw, expected):
    assert uc.sanitize_url(raw) == expected


@pytest.mark.parametrize("raw", [
    "",                       # empty
    None,                     # missing
    "   ",                    # blank
    "how to use excel",       # search words, not an address
    "file:///C:/secret.xlsx",  # local file
    "chrome://settings",      # browser internal
    "javascript:alert(1)",    # script
    "https://",               # host-less
])
def test_sanitize_url_rejected(raw):
    assert uc.sanitize_url(raw) is None


def test_sanitize_total_length_cap():
    url = uc.sanitize_url("https://x.corp/" + "p" * 500)
    assert url is not None
    assert len(url) <= uc.MAX_URL_LEN


# ---------------------------------------------------------------- browser detection

def test_is_browser_app():
    assert uc.is_browser_app("chrome.exe")
    assert uc.is_browser_app("Chrome.EXE")  # case-insensitive
    assert uc.is_browser_app("msedge.exe")
    assert not uc.is_browser_app("excel.exe")
    assert not uc.is_browser_app("")
    assert not uc.is_browser_app(None)


# ---------------------------------------------------------------- capture (guarded)

def test_capture_url_never_raises_on_non_windows():
    if os.name == "nt":
        pytest.skip("UIA path is Windows-only")
    assert uc.capture_url() is None
    assert uc.capture_url_for_app("chrome.exe") is None
    assert uc.capture_url_for_app("excel.exe") is None


# ---------------------------------------------------------------- mock collector

def test_mock_collector_emits_sanitized_urls():
    from workforce_agent.mock_collector import MockCollector
    mc = MockCollector(seed=1)
    events = [mc.next_event() for _ in range(14)]  # two full cycles
    browser_events = [e for e in events if e["app"] in ("chrome.exe", "msedge.exe")]
    assert browser_events, "browser scenarios must appear"
    for ev in browser_events:
        url = ev.get("url")
        assert url, "browser events must carry a sanitized url"
        assert "?" not in url and "#" not in url
        assert "@" not in url.split("://", 1)[1]
        assert url.startswith("http")


def test_mock_collector_non_browser_has_no_url():
    from workforce_agent.mock_collector import MockCollector
    mc = MockCollector(seed=1)
    events = [mc.next_event() for _ in range(7)]
    for ev in events:
        if ev["app"] not in ("chrome.exe", "msedge.exe"):
            assert "url" not in ev


# ---------------------------------------------------------------- config

def test_config_capture_browser_url(tmp_path):
    from workforce_agent.config import load_config
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("machine_id: T-01\ncapture_browser_url: true\n", encoding="utf-8")
    cfg = load_config(cfg_file)
    assert cfg.capture_browser_url is True

    cfg_file.write_text("machine_id: T-01\n", encoding="utf-8")
    assert load_config(cfg_file).capture_browser_url is False  # default off


# ---------------------------------------------------------------- viewer

def test_viewer_counts_urls(tmp_path):
    from workforce_agent import viewer
    f = tmp_path / "events_2026-12-05.jsonl"
    f.write_text("\n".join(json.dumps(e) for e in [
        {"app": "chrome.exe", "window_title": "Demo ERP", "url": "https://m.corp/FIN",
         "ts": "2026-12-05T08:00:00+00:00", "idle_sec": 0},
        {"app": "chrome.exe", "window_title": "Demo ERP", "url": "https://m.corp/FIN",
         "ts": "2026-12-05T08:00:30+00:00", "idle_sec": 0},
        {"app": "excel.exe", "window_title": "Budget", "ts": "2026-12-05T08:01:00+00:00",
         "idle_sec": 0},
    ]), encoding="utf-8")
    summary = viewer.summarize([f])
    assert summary["top_urls"] == [("https://m.corp/FIN", 2)]
    report = viewer.format_report(summary)
    assert "Top URLs" in report and "https://m.corp/FIN" in report


# ---------------------------------------------------------------- cli integration

def test_cli_simulate_writes_url_field(tmp_path):
    """End of pipeline: simulate run -> event files contain sanitized urls."""
    agent_home = tmp_path / "agent-home"
    env = dict(os.environ, WORKFORCE_AGENT_HOME=str(agent_home))
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "machine_id: URL-TEST\npoll_interval_sec: 0.2\nheartbeat_sec: 1\n"
        "retention_days: 30\ncapture_browser_url: true\n", encoding="utf-8")

    src = str(__import__("pathlib").Path(__file__).resolve().parent.parent / "src")
    py = sys.executable
    subprocess.run([py, "-m", "workforce_agent.cli", "consent", "--grant"],
                   env=env, cwd=src, capture_output=True, check=True)
    r = subprocess.run([py, "-m", "workforce_agent.cli", "run",
                        "--config", str(cfg), "--simulate", "--duration-sec", "3"],
                       env=env, cwd=src, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr

    files = sorted((agent_home / "events").glob("events_*.jsonl*"))
    assert files
    urls = []
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            ev = json.loads(line)
            if ev.get("url"):
                urls.append(ev["url"])
    assert urls, "simulate cycle must produce browser events with urls"
    for u in urls:
        assert "?" not in u and "#" not in u