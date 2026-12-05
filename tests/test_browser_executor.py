"""Tests for the Playwright browser executor — fake launcher, no real browser.

The real-browser path is proven on the target machine (Windows) via the e2e
demo; these tests cover the safety logic that must hold everywhere:
url allow-list, fail-fast, audit records, lazy import behaviour.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from workforce_agent.browser_executor import (
    PlaywrightExecutor, check_url)
from workforce_agent.runner import (
    NotAvailableError, get_executor, runs_path)


class FakePage:
    """Stand-in for playwright's Page — records navigation calls."""

    def __init__(self, fail_on: str | None = None):
        self.visited: list[str] = []
        self.fail_on = fail_on
        self.url = "about:blank"
        self.clicks: list[str] = []
        self.fills: list[tuple[str, str]] = []
        self.selects: list[tuple[str, str]] = []

    def title(self):
        return "Demo Page"

    def goto(self, url, wait_until="load", timeout=None):
        self.visited.append(url)
        self.url = url
        if self.fail_on and self.fail_on in url:
            raise RuntimeError(f"net::ERR_CONNECTION_REFUSED at {url}")

    def click(self, selector, timeout=None):
        self.clicks.append(selector)

    def fill(self, selector, value, timeout=None):
        self.fills.append((selector, value))

    def select_option(self, selector, value, timeout=None):
        self.selects.append((selector, value))

    def close(self):
        pass


def make_page(launcher_state: dict, fail_on: str | None = None):
    page = FakePage(fail_on=fail_on)
    launcher_state["page"] = page

    def launcher(headless, launch_kwargs):
        launcher_state["launched"] = (headless, launch_kwargs)
        return page, launcher_state.setdefault("closed", lambda: None)

    return launcher


def make_plan(actions: list[dict]) -> dict:
    return {
        "plan_id": "plan-wf-test-12345678",
        "workflow_id": "wf-test",
        "risk": "low",
        "risk_reasons": [],
        "actions": actions,
        "approval": None,
        "status": "planned",
    }


# ---------------------------------------------------------------- check_url

def test_check_url_allows_http_https_file():
    assert check_url("http://a.b/c") == "http://a.b/c"
    assert check_url("https://erp.example.com/FIN/dashboard") == "https://erp.example.com/FIN/dashboard"
    assert check_url("file:///C:/work/page.html") == "file:///C:/work/page.html"
    assert check_url("HTTP://A.B") == "HTTP://A.B"  # scheme case-insensitive


def test_check_url_rejects_dangerous_schemes():
    for bad in ("javascript:alert(1)", "data:text/html,x", "ftp://a.b",
                "", None, "erp.example.com/FIN"):
        with pytest.raises(ValueError):
            check_url(bad)


def test_check_url_rejects_embedded_credentials():
    with pytest.raises(ValueError, match="vault"):
        check_url("https://user:***@erp.example.com/FIN")


# ---------------------------------------------------------------- execute

def test_happy_path_launch_navigate_extract(tmp_path):
    state: dict = {}
    launcher = make_page(state)
    ex = PlaywrightExecutor(launcher=launcher)
    plan = make_plan([
        {"order": 1, "kind": "launch", "app": "chrome.exe", "target": "t"},
        {"order": 1, "kind": "navigate", "app": "chrome.exe",
         "url": "file:///C:/work/demo/page.html"},
        {"order": 2, "kind": "navigate", "app": "chrome.exe",
         "url": "https://example.com/fin"},
        {"order": 2, "kind": "extract", "app": "chrome.exe"},
    ])
    rp = runs_path(tmp_path / "registry")
    run = ex.execute(plan, rp)

    assert run["status"] == "completed"
    assert run["executor"] == "playwright"
    assert run["headless"] is True
    assert [r["result"] for r in run["actions"]] == ["ok", "ok", "ok", "ok"]
    # one isolated browser, both urls in order
    assert state["page"].visited == [
        "file:///C:/work/demo/page.html", "https://example.com/fin"]
    assert state["launched"] == (True, {})
    extract_detail = json.loads(run["actions"][3]["detail"])
    assert extract_detail["url"] == "https://example.com/fin"
    assert run["video"] is None  # no recording unless video_dir is set
    # audit record on disk
    logged = json.loads(rp.read_text(encoding="utf-8").strip())
    assert logged["run_id"] == run["run_id"]
    assert logged["plan_id"] == plan["plan_id"]


def test_non_browser_launch_is_skipped(tmp_path):
    state: dict = {}
    ex = PlaywrightExecutor(launcher=make_page(state))
    plan = make_plan([{"order": 1, "kind": "launch", "app": "excel.exe",
                       "target": "Budget.xlsx"}])
    run = ex.execute(plan, runs_path(tmp_path / "registry"))
    assert run["actions"][0]["result"] == "skipped"
    assert "launched" not in state  # no browser started


def test_blocked_url_fails_run_and_stops(tmp_path):
    state: dict = {}
    ex = PlaywrightExecutor(launcher=make_page(state))
    plan = make_plan([
        {"order": 1, "kind": "navigate", "app": "chrome.exe",
         "url": "javascript:alert(1)"},
        {"order": 2, "kind": "navigate", "app": "chrome.exe",
         "url": "https://example.com/never-reached"},
    ])
    rp = runs_path(tmp_path / "registry")
    run = ex.execute(plan, rp)
    assert run["status"] == "failed"
    assert run["actions"][-1]["result"] == "error"
    assert "not allowed" in run["actions"][-1]["detail"]
    assert state["page"].visited == []  # nothing navigated


def test_navigation_error_fail_fast_keeps_partial_audit(tmp_path):
    state: dict = {}
    launcher = make_page(state, fail_on="boom")
    ex = PlaywrightExecutor(launcher=launcher)
    plan = make_plan([
        {"order": 1, "kind": "navigate", "app": "chrome.exe",
         "url": "https://example.com/ok"},
        {"order": 2, "kind": "navigate", "app": "chrome.exe",
         "url": "https://example.com/boom"},
        {"order": 3, "kind": "navigate", "app": "chrome.exe",
         "url": "https://example.com/never"},
    ])
    run = ex.execute(plan, runs_path(tmp_path / "registry"))
    assert run["status"] == "failed"
    results = [r["result"] for r in run["actions"]]
    assert results == ["ok", "error"]  # fail-fast: third action never ran
    assert "boom" in run["actions"][1]["detail"]
    # reached the failing url but never the third one
    assert state["page"].visited == [
        "https://example.com/ok", "https://example.com/boom"]


def test_unsupported_kind_does_not_fail(tmp_path):
    state: dict = {}
    ex = PlaywrightExecutor(launcher=make_page(state))
    plan = make_plan([{"order": 1, "kind": "teleport", "to": "mars"}])
    run = ex.execute(plan, runs_path(tmp_path / "registry"))
    assert run["status"] == "completed"
    assert run["actions"][0]["result"] == "unsupported"


class FakeVideoPage(FakePage):
    """Page that reports a recording path (playwright video support).

    playwright returns a Path object, not str — the fake mimics that so the
    JSON-serialisation path is covered (a real WindowsPath bug was caught
    this way on DATABASE-AI).
    """

    def __init__(self):
        super().__init__()
        self.video = type("FakeVideo", (), {
            "path": lambda self: Path(r"C:\demo\video-001.webm")})()


def test_video_path_recorded_when_page_has_video(tmp_path):
    page = FakeVideoPage()
    ex = PlaywrightExecutor(launcher=lambda h, kw: (page, lambda: None))
    plan = make_plan([{"order": 1, "kind": "navigate", "app": "chrome.exe",
                       "url": "https://example.com/fin"}])
    rp = runs_path(tmp_path / "registry")
    run = ex.execute(plan, rp)
    assert run["video"] == r"C:\demo\video-001.webm"
    logged = json.loads(rp.read_text(encoding="utf-8").strip())
    assert logged["video"] == r"C:\demo\video-001.webm"


def test_wait_kind(tmp_path):
    state: dict = {}
    ex = PlaywrightExecutor(launcher=make_page(state))
    plan = make_plan([{"order": 1, "kind": "wait", "seconds": 0.05}])
    run = ex.execute(plan, runs_path(tmp_path / "registry"))
    assert run["actions"][0]["result"] == "ok"


def test_missing_playwright_raises_not_available(tmp_path):
    def broken_launcher(headless, launch_kwargs):
        raise NotAvailableError("pip install playwright && playwright install chromium")

    ex = PlaywrightExecutor(launcher=broken_launcher)
    plan = make_plan([{"order": 1, "kind": "launch", "app": "chrome.exe",
                       "target": ""}])
    with pytest.raises(NotAvailableError):
        ex.execute(plan, runs_path(tmp_path / "registry"))


# ---------------------------------------------------------------- wiring

def test_get_executor_playwright_lazy():
    ex = get_executor("playwright")  # must not import playwright here
    assert ex.name == "playwright"
    assert ex.headless is True


def test_get_executor_unknown_still_refused():
    with pytest.raises(NotAvailableError, match="browser-use|unknown executor"):
        get_executor("browser-use")

# ---------------------------------------------------------------- form actions

def test_click_type_fill_select_actions(tmp_path):
    page = FakePage()
    ex = PlaywrightExecutor(launcher=lambda h, kw: (page, lambda: None))
    plan = make_plan([
        {"order": 1, "kind": "click", "app": "chrome.exe",
         "selector": "#login-btn"},
        {"order": 1, "kind": "fill", "app": "chrome.exe",
         "selector": "#user", "text": "operator1"},
        {"order": 1, "kind": "type", "app": "chrome.exe",
         "selector": "#note", "text": "hello"},
        {"order": 2, "kind": "select", "app": "chrome.exe",
         "selector": "#company", "value": "example-co"},
    ])
    run = ex.execute(plan, runs_path(tmp_path / "registry"))
    assert run["status"] == "completed"
    assert [r["result"] for r in run["actions"]] == ["ok"] * 4
    assert page.clicks == ["#login-btn"]
    assert page.fills == [("#user", "operator1"), ("#note", "hello")]
    assert page.selects == [("#company", "example-co")]
    assert "filled literal text" in run["actions"][1]["detail"]


def test_credential_resolved_from_vault_never_logged(tmp_path):
    # runtime-generated name + value: secret-looking literals must never
    # appear in source (gateway redaction lesson) — generate at test time
    import secrets as _sec
    from workforce_agent.vault import Vault
    cred_name = "cred-" + _sec.token_hex(4)
    secret = "v-" + _sec.token_urlsafe(12)
    vault_path = tmp_path / "vault.json"
    Vault(vault_path).store(cred_name, secret)

    page = FakePage()
    ex = PlaywrightExecutor(launcher=lambda h, kw: (page, lambda: None),
                            vault_path=vault_path)
    plan = make_plan([
        {"order": 1, "kind": "fill", "app": "chrome.exe",
         "selector": "#user", "credential": cred_name},
    ])
    rp = runs_path(tmp_path / "registry")
    run = ex.execute(plan, rp)
    assert run["status"] == "completed"
    assert page.fills == [("#user", secret)]   # the field got the real value
    logged = rp.read_text(encoding="utf-8")
    assert secret not in logged                # but the audit never contains it
    assert cred_name in logged                 # the NAME is auditable
    assert "value not logged" in run["actions"][0]["detail"]


def test_credential_without_vault_fails(tmp_path):
    page = FakePage()
    ex = PlaywrightExecutor(launcher=lambda h, kw: (page, lambda: None))
    plan = make_plan([
        {"order": 1, "kind": "fill", "app": "chrome.exe",
         "selector": "#user", "credential": "***"},
    ])
    run = ex.execute(plan, runs_path(tmp_path / "registry"))
    assert run["status"] == "failed"
    assert "vault" in run["actions"][-1]["detail"]
    assert page.fills == []


def test_unknown_credential_fails_fast(tmp_path):
    page = FakePage()
    ex = PlaywrightExecutor(launcher=lambda h, kw: (page, lambda: None),
                            vault_path=tmp_path / "vault.json")  # no vault file
    plan = make_plan([
        {"order": 1, "kind": "fill", "app": "chrome.exe",
         "selector": "#user", "credential": "***"},
    ])
    run = ex.execute(plan, runs_path(tmp_path / "registry"))
    assert run["status"] == "failed"
    assert "no such credential" in run["actions"][-1]["detail"]
    assert page.fills == []



# ---------------------------------------------------------------- fallbacks

class _Loc:
    def __init__(self, n):
        self.n = n

    def count(self):
        if self.n is None:
            raise ValueError("bad selector")
        return self.n


class _FallbackPage(FakePage):
    def __init__(self, counts):
        super().__init__()
        self.counts = counts

    def locator(self, sel):
        return _Loc(self.counts.get(sel, 0))


def test_fallback_selector_used_when_primary_missing():
    page = _FallbackPage({"#gone": 0, "role=button[name=\"Save\"]": 2, "text=\"Save\"": 1})
    ex = PlaywrightExecutor(launcher=lambda h, kw: (page, lambda: None), timeout_ms=300)
    _, sel = ex._resolve_selector(page, {"selector": "#gone",
                                      "fallbacks": ['role=button[name="Save"]', 'text="Save"']})
    assert sel == 'text="Save"'      # first one matching exactly one element


def test_fallback_raises_when_nothing_unique():
    page = _FallbackPage({"#a": 0, "#b": None})
    ex = PlaywrightExecutor(launcher=lambda h, kw: (page, lambda: None), timeout_ms=300)
    with pytest.raises(LookupError):
        ex._resolve_selector(page, {"selector": "#a", "fallbacks": ["#b"]})
