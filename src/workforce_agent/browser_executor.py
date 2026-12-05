"""Real browser executor (phase 3) — Playwright-driven, headless by default.

Safety model (enforced in code, not documentation):
- only reachable through runner.run_workflow: the workflow must be "approved"
  in the registry and high-risk plans require a human approval record first
  (the gate lives in runner.py — this executor never bypasses it)
- drives its OWN isolated browser instance (Playwright Chromium) — never the
  user's desktop, never the user's browser profile or windows
- URL allow-list: http, https, file only; javascript:/data:/other schemes and
  URLs embedding credentials (user:pass@host) are rejected before navigation
- no screenshots, no video, no keystroke capture (PDPA policy): the audit
  trail is text records in runs.jsonl only. Exception: `video_dir` is an
  opt-in flag for DEMO/DEBUG of the isolated browser only (it records the
  agent's own synthetic pages, never user sessions) — never enable it on
  observed machines or real user workflows
- missing playwright package -> NotAvailableError with install instructions
  (lazy import; the core package never requires playwright)
- fail-fast: the first error stops the run; completed actions are still
  recorded so the audit trail shows exactly how far it got
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from .runner import NotAvailableError

# apps whose "launch" action means "make sure a browser context is ready"
BROWSER_APPS = {
    "chrome.exe", "chromium.exe", "msedge.exe", "chrome", "chromium",
    "msedge", "edge", "browser", "google chrome", "",
}

ALLOWED_SCHEMES = ("http://", "https://", "file://")

_INSTALL_HINT = (
    "browser executor requires playwright: "
    "pip install playwright && playwright install chromium")


def check_url(url) -> str:
    """Validate a navigation target. Returns the url or raises ValueError."""
    u = str(url or "").strip()
    low = u.lower()
    if not u or not low.startswith(ALLOWED_SCHEMES):
        raise ValueError(
            f"url scheme not allowed by browser executor (allow-list: "
            f"{', '.join(ALLOWED_SCHEMES)}): {url!r}")
    # credentials inside the url would end up in logs/history — reject
    authority = low.split("://", 1)[1].split("/", 1)[0]
    if "@" in authority:
        raise ValueError(
            "url embeds credentials (user:***@host) — store secrets in the "
            "vault and reference them by name instead")
    return u


def _default_launcher(headless: bool, launch_kwargs: dict,
                      video_dir: str | None = None):
    """Launch an isolated Playwright Chromium. Returns (page, cleanup)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - depends on env
        raise NotAvailableError(_INSTALL_HINT) from exc
    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=headless, **launch_kwargs)
    if video_dir:
        Path(video_dir).mkdir(parents=True, exist_ok=True)
        context = browser.new_context(
            viewport={"width": 1280, "height": 720},
            record_video_dir=str(video_dir),
            record_video_size={"width": 1280, "height": 720})
        page = context.new_page()
    else:
        page = browser.new_page()

    def cleanup() -> None:
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass

    return page, cleanup


class PlaywrightExecutor:
    """Executes approved plans in a real (headless) browser.

    ``launcher`` is injectable for tests: callable(headless, launch_kwargs)
    -> (page_like, cleanup_callable).
    """

    name = "playwright"

    def __init__(self, headless: bool = True, timeout_ms: int = 30000,
                 launcher=None, launch_kwargs: dict | None = None,
                 video_dir: str | None = None):
        self.headless = headless
        self.timeout_ms = int(timeout_ms)
        self.video_dir = video_dir  # opt-in demo recording; None = off (PDPA)
        if launcher is None:
            self.launcher = (lambda h, kw:
                             _default_launcher(h, kw, video_dir))
        else:
            self.launcher = launcher
        self.launch_kwargs = launch_kwargs or {}
        self._page = None
        self._cleanup = None

    # ------------------------------------------------------------ lifecycle

    def _ensure_page(self):
        if self._page is None:
            page, cleanup = self.launcher(self.headless, self.launch_kwargs)
            self._page = page
            self._cleanup = cleanup
        return self._page

    def close(self) -> None:
        if self._cleanup is not None:
            try:
                self._cleanup()
            finally:
                self._page = None
                self._cleanup = None

    # ------------------------------------------------------------ execution

    def execute(self, plan: dict, runs_path: Path) -> dict:
        records: list[dict] = []
        status = "completed"
        video_path = None
        try:
            for act in plan["actions"]:
                rec = {
                    "order": act.get("order"),
                    "kind": act.get("kind"),
                    "app": act.get("app"),
                    "url": act.get("url"),
                    "target": act.get("target"),
                }
                t0 = time.monotonic()
                try:
                    self._do_action(act, rec)
                except NotAvailableError:
                    rec["duration_ms"] = int((time.monotonic() - t0) * 1000)
                    records.append(rec)
                    raise  # configuration problem, not an execution failure
                except Exception as exc:
                    rec["result"] = "error"
                    rec["detail"] = f"{type(exc).__name__}: {exc}"
                    status = "failed"
                rec["duration_ms"] = int((time.monotonic() - t0) * 1000)
                records.append(rec)
                if status == "failed":
                    break  # fail-fast: stop at the first error
            # capture the recording path while the page is still alive;
            # playwright finalizes the file when the context closes
            page = self._page
            video = getattr(page, "video", None) if page is not None else None
            if video is not None:
                try:
                    # playwright returns a Path object — coerce to str for JSON
                    video_path = str(video.path())
                except Exception:
                    video_path = None
        finally:
            self.close()

        run = {
            "run_id": (f"run-{plan['plan_id']}-"
                       f"{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"),
            "plan_id": plan["plan_id"],
            "workflow_id": plan["workflow_id"],
            "executor": self.name,
            "headless": self.headless,
            "risk": plan["risk"],
            "approved_by": (plan.get("approval") or {}).get("by"),
            "executed_at": datetime.now(timezone.utc).isoformat(),
            "actions": records,
            "status": status,
            "video": video_path,
        }
        runs_path.parent.mkdir(parents=True, exist_ok=True)
        with open(runs_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(run, ensure_ascii=False) + "\n")
        return run

    def _do_action(self, act: dict, rec: dict) -> None:
        kind = act.get("kind")
        if kind == "launch":
            app = str(act.get("app") or "").lower()
            if app in BROWSER_APPS:
                self._ensure_page()
                rec["result"] = "ok"
                rec["detail"] = "isolated browser context ready"
            else:
                rec["result"] = "skipped"
                rec["detail"] = (f"non-browser app '{act.get('app')}' — browser "
                                 "executor only drives web pages")
        elif kind == "navigate":
            url = check_url(act.get("url"))
            page = self._ensure_page()
            page.goto(url, wait_until="load", timeout=self.timeout_ms)
            rec["result"] = "ok"
            try:
                rec["detail"] = f"page title: {page.title()!r}"
            except Exception:
                rec["detail"] = "navigated (title unavailable)"
        elif kind == "wait":
            seconds = float(act.get("seconds") or 1.0)
            time.sleep(min(seconds, 60.0))
            rec["result"] = "ok"
            rec["detail"] = f"waited {seconds}s"
        elif kind == "extract":
            page = self._ensure_page()
            rec["result"] = "ok"
            rec["detail"] = json.dumps(
                {"title": page.title(), "url": page.url}, ensure_ascii=False)
        else:
            rec["result"] = "unsupported"
            rec["detail"] = f"kind '{kind}' is not implemented"