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

Verification layer (concepts adopted from OpenAdapt, MIT — see verified.py):
- commit-boundary read-back: an action carrying "verify" is only "ok" when
  the observable evidence is found on the page afterwards; an unverified
  write fails the run (stop instead of guessing)
- duplicate-submit guard: a click carrying "success_marker" is skipped when
  the marker already exists (the write already landed — never submit twice)
- signed receipts: every executed run appends a chain-signed receipt to
  receipts.jsonl next to runs.jsonl (verify with: workforce-runner
  verify-chain --registry ...)
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from .runner import NotAvailableError
from .verified import (ReceiptChain, marker_present, observe_readback,
                       validate_verification_fields)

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
            "url embeds credentials (user:pass@host) — store secrets in the "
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
                 video_dir: str | None = None, vault_path=None,
                 grant_ttl_sec: float = 300.0):
        self.headless = headless
        self.timeout_ms = int(timeout_ms)
        self.video_dir = video_dir  # opt-in demo recording; None = off (PDPA)
        self.grant_ttl_sec = float(grant_ttl_sec)
        self.vault = None
        if vault_path is not None:
            from .vault import Vault
            self.vault = Vault(vault_path)
        if launcher is None:
            self.launcher = (lambda h, kw:
                             _default_launcher(h, kw, video_dir))
        else:
            self.launcher = launcher
        self.launch_kwargs = launch_kwargs or {}
        self._page = None
        self._cleanup = None
        self._task_id = None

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
        run_id = (f"run-{plan['plan_id']}-"
                  f"{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}")
        # vault grants are bound to this task id for the whole run
        self._task_id = run_id
        # evaluate actions persist their result payloads beside the audit log
        self._data_dir = Path(runs_path).parent / "data"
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
                    validate_verification_fields(act)
                    self._do_action(act, rec)
                except NotAvailableError:
                    rec["duration_ms"] = int((time.monotonic() - t0) * 1000)
                    records.append(rec)
                    raise  # configuration problem, not an execution failure
                except Exception as exc:
                    rec["result"] = "error"
                    rec["detail"] = f"{type(exc).__name__}: {exc}"
                    status = "failed"
                else:
                    # commit-boundary verification: read the observable
                    # evidence back instead of trusting "no exception raised"
                    if rec.get("result") == "ok" and act.get("verify"):
                        obs = observe_readback(self._page, act["verify"])
                        rec["verify"] = obs
                        if not obs["observed"]:
                            rec["result"] = "unverified"
                            rec["detail"] = (
                                f"{rec.get('detail', '')}; read-back FAILED "
                                f"({obs['check']})")
                if rec.get("result") == "unverified":
                    status = "failed"  # stop instead of guessing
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
            "run_id": run_id,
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
        # chain-signed receipt for this run (OpenAdapt-style audit receipt);
        # records only — sanitized audit fields, never secret values
        chain = ReceiptChain(runs_path.parent / "receipts.jsonl")
        receipt = chain.append({
            "kind": "run",
            "run_id": run_id,
            "plan_id": plan["plan_id"],
            "workflow_id": plan["workflow_id"],
            "executor": self.name,
            "risk": plan["risk"],
            "approved_by": (plan.get("approval") or {}).get("by"),
            "status": status,
            "actions": records,
            "video": video_path,
        })
        run["receipt_hash"] = receipt["chain_hash"][:16]
        run["receipt_signed"] = bool(receipt.get("signature"))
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
            marker = str(act.get("marker") or "").strip()
            if marker:
                # deterministic readiness gate: poll until the marker shows
                # up (CSS selector or text), fail on timeout — never
                # sleep-and-guess on JS-heavy SPAs
                page = self._ensure_page()
                t0 = time.monotonic()
                while True:
                    if marker_present(page, marker):
                        break
                    if time.monotonic() - t0 >= seconds:
                        raise TimeoutError(
                            f"wait marker {marker!r} not present within "
                            f"{seconds:g}s")
                    time.sleep(0.5)
                rec["result"] = "ok"
                rec["detail"] = (f"waited {time.monotonic() - t0:.1f}s "
                                 f"for marker {marker!r}")
            else:
                time.sleep(min(seconds, 60.0))
                rec["result"] = "ok"
                rec["detail"] = f"waited {seconds}s"
        elif kind == "click":
            sel = act.get("selector")
            if not str(sel or "").strip():
                raise ValueError("click action requires 'selector'")
            page = self._ensure_page()
            # duplicate-submit guard: if the success marker already exists the
            # write already landed — skip instead of submitting twice
            marker = act.get("success_marker")
            if marker and marker_present(page, str(marker)):
                rec["result"] = "skipped-duplicate"
                rec["detail"] = (
                    f"duplicate-submit guard: marker {str(marker)!r} already "
                    "present — click skipped (write already landed)")
                return
            page.click(sel, timeout=self.timeout_ms)
            rec["result"] = "ok"
            rec["detail"] = f"clicked {sel}"
        elif kind in ("type", "fill"):
            sel = act.get("selector")
            if not str(sel or "").strip():
                raise ValueError(f"{kind} action requires 'selector'")
            value, detail = self._resolve_field_text(act)
            page = self._ensure_page()
            delay_ms = act.get("delay_ms")
            if (isinstance(delay_ms, (int, float))
                    and not isinstance(delay_ms, bool) and delay_ms > 0):
                # visible typing (demo/video): keystroke-by-keystroke input
                # instead of an instant fill — slower, but shows the data
                # entry happening on screen and in the recording
                page.type(sel, value, delay=float(delay_ms),
                          timeout=self.timeout_ms)
                rec["result"] = "ok"
                rec["detail"] = f"{detail} (typed visibly, {delay_ms}ms/char)"
            else:
                page.fill(sel, value, timeout=self.timeout_ms)
                rec["result"] = "ok"
                rec["detail"] = detail
        elif kind == "select":
            sel = act.get("selector")
            val = act.get("value")
            if not str(sel or "").strip() or val in (None, ""):
                raise ValueError(
                    "select action requires 'selector' and 'value'")
            page = self._ensure_page()
            page.select_option(sel, str(val), timeout=self.timeout_ms)
            rec["result"] = "ok"
            rec["detail"] = f"selected '{val}' in {sel}"
        elif kind == "evaluate":
            js = str(act.get("js") or "").strip()
            if not js:
                raise ValueError("evaluate action requires 'js'")
            page = self._ensure_page()
            # Playwright treats strings as expressions; function strings are
            # wrapped into an IIFE so they actually get called. Already-
            # invoked IIFEs are passed through untouched.
            expr = js
            if not expr.endswith(")()"):
                if (expr.startswith("async") or expr.startswith("function")
                        or re.match(r"^\(.*\)\s*=>", expr, re.S)):
                    expr = f"({expr})()"
            result = page.evaluate(expr)
            if isinstance(result, dict) and result.get("error"):
                raise RuntimeError(
                    f"evaluate returned error: {result['error']}")
            payload = json.dumps(result, ensure_ascii=False)
            if len(payload) > 100 * 1024 * 1024:
                raise RuntimeError(
                    "evaluate result exceeds 100 MB - refusing to save")
            out_name = (str(act.get("out") or "").strip()
                        or f"evaluate-{act.get('order')}.json")
            out_name = re.sub(r"[^A-Za-z0-9._-]", "_", out_name)
            self._data_dir.mkdir(parents=True, exist_ok=True)
            out_path = self._data_dir / out_name
            out_path.write_text(payload, encoding="utf-8")
            n_rows = None
            if (isinstance(result, dict)
                    and isinstance(result.get("rows"), list)):
                n_rows = len(result["rows"])
            elif isinstance(result, list):
                n_rows = len(result)
            rec["result"] = "ok"
            rec["detail"] = (f"evaluate -> data/{out_name} "
                             f"({len(payload)} bytes"
                             + (f", rows={n_rows}" if n_rows is not None else "")
                             + ")")
        elif kind == "extract":
            page = self._ensure_page()
            rec["result"] = "ok"
            rec["detail"] = json.dumps(
                {"title": page.title(), "url": page.url}, ensure_ascii=False)
        else:
            rec["result"] = "unsupported"
            rec["detail"] = f"kind '{kind}' is not implemented"

    def _resolve_field_text(self, act: dict) -> tuple[str, str]:
        """Return (value, audit-detail) for type/fill actions.

        Text sources, in order:
        1. literal "text" (non-secret values only — never put secrets here)
        2. "credential": a vault NAME — a fresh short-lived grant is issued
           for this run's task id, resolved once, and the value is NEVER
           written to the audit record (only the name appears in detail)
        VaultError (unknown/expired credential) propagates -> fail-fast.
        """
        text = act.get("text")
        if text is not None and str(text) != "":
            return str(text), "filled literal text"
        cred = str(act.get("credential") or "").strip()
        if not cred:
            raise ValueError(
                "type/fill requires 'text' or 'credential' (vault name)")
        if self.vault is None:
            raise ValueError(
                f"action references credential '{cred}' but no vault is "
                "configured — run with --vault-path (or store the credential "
                "first: workforce-runner vault store <name>)")
        grant_id = self.vault.issue(
            cred, task_id=self._task_id or "adhoc",
            ttl_sec=self.grant_ttl_sec)
        value = self.vault.resolve(grant_id)  # NEVER log `value`
        return value, (f"filled from vault credential:{cred} "
                       "(value not logged)")