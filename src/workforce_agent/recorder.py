"""Auto action recording — WHAT element the user clicked / filled, never WHAT they typed.

This is the "learn HOW" layer on top of the app/window events: it records
UI actions (click, fill, select) as element metadata so a recorded session
can be turned into a `workforce-runner design` spec that an AI agent can
replay after human review.

Privacy rules enforced here (not just documented):

- Field values are never stored. A `fill` action only says WHICH field
  changed; the raw source may compare values in memory to detect a change
  but must not pass them in (any `value`/`text` key is stripped anyway).
- Password fields (UIA IsPassword) and elements / windows whose name looks
  sensitive (password, OTP, credit card ...) are dropped entirely.
- Scope: when `allow_apps` is set, ONLY those apps are recorded
  (allow list beats deny list for minimization); `deny_apps` always wins.
- The user can pause recording at any time (`workforce-agent pause`),
  and recording requires a separate, explicit consent flag for actions.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .privacy import is_sensitive_text, scrub_pii
from .url_capture import sanitize_url

ACTION_KINDS = ("click", "fill", "select")
BROWSER_APPS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe"}
MAX_NAME_LEN = 120

# UIA control type -> ARIA role (for Playwright `role=` selectors)
ROLE_MAP = {
    "ButtonControl": "button",
    "SplitButtonControl": "button",
    "HyperlinkControl": "link",
    "EditControl": "textbox",
    "DocumentControl": "textbox",
    "ComboBoxControl": "combobox",
    "CheckBoxControl": "checkbox",
    "RadioButtonControl": "radio",
    "MenuItemControl": "menuitem",
    "TabItemControl": "tab",
    "ListItemControl": "option",
    "TreeItemControl": "treeitem",
}

# A fill action exported from a recording carries this placeholder instead
# of a value. The runner refuses any action that still contains it, so a
# human MUST decide what the agent types (literal text or a vault name).
FIELD_PLACEHOLDER_PREFIX = "{{FIELD:"


# ---------------------------------------------------------------- scope

class AppScope:
    """Which apps may be recorded. deny always wins; allow (if set) restricts."""

    def __init__(self, allow_apps: list[str] | None = None,
                 deny_apps: list[str] | None = None):
        self.allow = {a.lower() for a in (allow_apps or [])}
        self.deny = {a.lower() for a in (deny_apps or [])}

    def allowed(self, app: str) -> bool:
        a = (app or "").lower()
        if not a or a in self.deny:
            return False
        if self.allow and a not in self.allow:
            return False
        return True


# ---------------------------------------------------------------- sanitize

def _clean_name(name) -> str:
    text = re.sub(r"\s+", " ", str(name or "")).strip()
    return scrub_pii(text)[:MAX_NAME_LEN]


def sanitize_action(raw: dict, scope: AppScope | None = None) -> dict | None:
    """Turn a raw action from an action source into a storable record.

    Returns None when the action must not be stored at all.
    Only whitelisted keys survive — anything else (values, text, coordinates
    of the screen content ...) is discarded by construction.
    """
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    if kind not in ACTION_KINDS:
        return None
    app = str(raw.get("app") or "")
    if scope is not None and not scope.allowed(app):
        return None
    el = raw.get("element") or {}
    if not isinstance(el, dict):
        return None
    if el.get("is_password"):
        return None

    name = _clean_name(el.get("name"))
    title = _clean_name(raw.get("window_title"))
    automation_id = _clean_name(el.get("automation_id"))
    if any(is_sensitive_text(t) for t in (name, title, automation_id)):
        return None

    rec = {
        "kind": kind,
        "app": app,
        "window_title": title,
        "element": {
            "name": name,
            "control_type": _clean_name(el.get("control_type")),
            "automation_id": automation_id,
        },
    }
    if raw.get("url"):
        url = sanitize_url(str(raw["url"]))
        if url and not is_sensitive_text(url):
            rec["url"] = url
    if kind == "select":
        # the chosen option label is UI text, not user-typed data — keep it
        # unless it looks sensitive
        option = _clean_name(raw.get("option"))
        if option and not is_sensitive_text(option):
            rec["option"] = option
    return rec


# ---------------------------------------------------------------- pause

class PauseControl:
    """User-controlled pause switch stored next to consent.json."""

    def __init__(self, base_dir: str | Path):
        self.path = Path(base_dir) / "pause.json"

    def pause(self, minutes: float | None = None,
              now: datetime | None = None) -> dict:
        now = now or datetime.now(timezone.utc)
        until = (now + timedelta(minutes=minutes)).isoformat() if minutes else None
        record = {"paused_at": now.isoformat(), "until": until}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(record), encoding="utf-8")
        return record

    def resume(self) -> None:
        if self.path.exists():
            self.path.unlink()

    def is_paused(self, now: datetime | None = None) -> bool:
        if not self.path.exists():
            return False
        try:
            record = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return True  # unreadable pause file: fail closed (stay paused)
        until = record.get("until")
        if not until:
            return True
        now = now or datetime.now(timezone.utc)
        try:
            if now >= datetime.fromisoformat(until):
                self.resume()
                return False
        except ValueError:
            return True
        return True

    def status(self) -> dict | None:
        if not self.is_paused():
            return None
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"paused_at": None, "until": None}


# ---------------------------------------------------------------- storage

ACTION_FILE_RE = re.compile(r"actions_(\d{4}-\d{2}-\d{2})\.jsonl$")


class ActionLog:
    """Daily JSONL files of sanitized actions with retention pruning."""

    def __init__(self, action_dir: str | Path, retention_days: int = 30):
        self.dir = Path(action_dir)
        self.retention_days = retention_days

    def write(self, rec: dict, now: datetime | None = None) -> Path:
        now = now or datetime.now(timezone.utc)
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"actions_{now:%Y-%m-%d}.jsonl"
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return path

    def read(self, files: list[Path] | None = None) -> list[dict]:
        files = files or sorted(self.dir.glob("actions_*.jsonl"))
        out: list[dict] = []
        for p in files:
            for line in Path(p).read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return out

    def prune(self, now: datetime | None = None) -> list[Path]:
        now = now or datetime.now(timezone.utc)
        cutoff = now - timedelta(days=self.retention_days)
        removed: list[Path] = []
        if not self.dir.exists():
            return removed
        for p in sorted(self.dir.glob("actions_*.jsonl")):
            m = ACTION_FILE_RE.search(p.name)
            if not m:
                continue
            d = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if d < cutoff:
                p.unlink()
                removed.append(p)
        return removed


# ---------------------------------------------------------------- sessions

def split_sessions(actions: list[dict], gap_sec: float = 900.0) -> list[list[dict]]:
    """Split actions into sessions on gaps longer than gap_sec."""
    sessions: list[list[dict]] = []
    last = None
    for a in actions:
        try:
            ts = datetime.fromisoformat(str(a.get("ts")))
        except ValueError:
            continue
        if last is None or (ts - last).total_seconds() > gap_sec:
            sessions.append([])
        sessions[-1].append(a)
        last = ts
    return sessions


# ---------------------------------------------------------------- export

def _quote(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


_CSS_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


def element_selectors(el: dict) -> list[str]:
    """Several ways to find the same element, most reliable first.

    The bot tries them in order and uses the first that matches exactly one
    element, so a page without accessible names (only ids), or one whose
    ids change between releases (only names), still works.
    In Chrome/Edge the UIA AutomationId of a web element is its HTML id.
    """
    name = _clean_name(el.get("name"))
    aid = _clean_name(el.get("automation_id"))
    role = ROLE_MAP.get(str(el.get("control_type") or ""))
    out: list[str] = []
    if aid:
        out.append(f"#{aid}" if _CSS_ID.match(aid) else f'[id="{_quote(aid)}"]')
    if role and name:
        out.append(f'role={role}[name="{_quote(name)}"]')
    if name:
        out.append(f'[aria-label="{_quote(name)}"]')
        if role in ("textbox", "combobox"):
            out.append(f'[placeholder="{_quote(name)}"]')
        if role not in ("textbox", "combobox"):
            out.append(f'text="{_quote(name)}"')
    seen, uniq = set(), []
    for s_ in out:
        if s_ not in seen:
            seen.add(s_)
            uniq.append(s_)
    return uniq


def element_selector(el: dict) -> str:
    """Primary (most reliable) selector, or "" when none can be built."""
    sels = element_selectors(el)
    return sels[0] if sels else ""


def actions_to_spec(actions: list[dict], machine_id: str,
                    note: str = "") -> dict:
    """Convert one recorded session into a `workforce-runner design` spec.

    Only browser actions become executable steps (the runner's real
    executor is Playwright). Desktop-app actions are listed under
    `skipped` so the reviewer still sees the full picture.
    Fill steps get a {{FIELD:...}} placeholder the runner refuses to run
    until a human replaces it with literal text or a vault credential name.
    """
    steps: list[dict] = []
    skipped: list[dict] = []
    current_url = None
    for a in actions:
        app = str(a.get("app") or "").lower()
        el = a.get("element") or {}
        label = el.get("name") or el.get("automation_id") or "?"
        if app not in BROWSER_APPS:
            skipped.append({"app": a.get("app"), "kind": a.get("kind"),
                            "element": label,
                            "reason": "desktop app — not replayable by the browser executor"})
            continue
        url = a.get("url")
        if url and url != current_url:
            steps.append({"kind": "navigate", "url": url})
            current_url = url
        sels = element_selectors(el)
        selector = sels[0] if sels else ""
        extra = {"fallbacks": sels[1:]} if len(sels) > 1 else {}
        if not selector:
            skipped.append({"app": a.get("app"), "kind": a.get("kind"),
                            "element": label, "reason": "element has no name"})
            continue
        if a.get("kind") == "click":
            steps.append({"kind": "click", "selector": selector, **extra})
        elif a.get("kind") == "fill":
            steps.append({"kind": "fill", "selector": selector, **extra,
                          "text": f"{FIELD_PLACEHOLDER_PREFIX}{label}}}}}"})
        elif a.get("kind") == "select":
            if a.get("option"):
                steps.append({"kind": "select", "selector": selector, **extra,
                              "value": a["option"]})
            else:
                skipped.append({"app": a.get("app"), "kind": "select",
                                "element": label, "reason": "option not recorded"})
    # collapse consecutive duplicates (double clicks, repeated focus)
    deduped: list[dict] = []
    for s in steps:
        if not deduped or deduped[-1] != s:
            deduped.append(s)
    return {
        "machine_id": machine_id,
        "note": note or "recorded session — review every step before design",
        "source": "auto-recording",
        "needs_review": any(FIELD_PLACEHOLDER_PREFIX in str(s.get("text", ""))
                            for s in deduped),
        "actions": deduped,
        "skipped": skipped,
    }
