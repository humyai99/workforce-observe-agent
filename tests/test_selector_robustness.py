"""Real-browser check: recorded element -> selector candidates -> bot finds it,
on page styles that break single-strategy selectors. Skipped without Playwright."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from workforce_agent.browser_executor import PlaywrightExecutor
from workforce_agent.recorder import element_selectors

sync_api = pytest.importorskip("playwright.sync_api")
PAGES = Path(__file__).parent / "pages"
CHROME = os.environ.get("WFA_CHROMIUM") or next(
    (str(p) for p in Path("/opt/pw-browsers").glob("chromium-*/chrome-linux*/chrome")), None)

U = lambda n, a="": {"name": n, "control_type": "EditControl", "automation_id": a}  # noqa: E731
B = lambda n, a="": {"name": n, "control_type": "ButtonControl", "automation_id": a}  # noqa: E731
CASES = [
    ("id_only", "a_id_only.html", U("Enter Username", "userid"), B("", "btn-login")),
    ("labels_no_id", "b_labels_no_id.html", U("Username"), B("Sign in")),
    ("dynamic_ids", "c_dynamic_ids.html", U("Username", "ctl00_x9_U_1234"), B("Sign in", "btn_10001")),
    ("shadow_dom", "d_shadow.html", U("Username", "userid"), B("Sign in")),
    ("late_render", "e_late.html", U("Enter Username", "userid"), B("Sign in", "go")),
    ("iframe", "f_iframe.html", U("Enter Username", "userid"), B("", "btn-login")),
]


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            br = p.chromium.launch(**({"executable_path": CHROME} if CHROME else {}))
        except Exception as exc:
            pytest.skip(f"no chromium: {exc}")
        yield br
        br.close()


@pytest.mark.parametrize("name,page_file,field,button", CASES, ids=[c[0] for c in CASES])
def test_bot_finds_elements(browser, tmp_path, name, page_file, field, button):
    pg = browser.new_page()
    ex = PlaywrightExecutor(launcher=lambda h, kw: (pg, lambda: None), timeout_ms=5000)
    fs, bs = element_selectors(field), element_selectors(button)
    acts = [{"order": 1, "kind": "navigate", "url": (PAGES / page_file).as_uri()},
            {"order": 2, "kind": "fill", "selector": fs[0], "fallbacks": fs[1:], "text": "demo"},
            {"order": 3, "kind": "click", "selector": bs[0], "fallbacks": bs[1:]}]
    run = ex.execute({"plan_id": "t", "workflow_id": "t", "risk": "low",
                      "approval": None, "actions": acts}, tmp_path / "runs.jsonl")
    titles = [pg.title()] + [f.evaluate("document.title") for f in pg.frames[1:]]
    assert run["status"] == "completed", run["actions"]
    assert any(t.startswith("OK:demo") for t in titles)
    pg.close()
