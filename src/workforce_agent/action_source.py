"""Raw UI action sources: Windows UI Automation and a simulator.

A source yields raw action dicts:
    {"kind": "click"|"fill"|"select", "app", "window_title", "url"?,
     "element": {"name", "control_type", "automation_id", "is_password"},
     "option"?}
Raw dicts go through recorder.sanitize_action() before anything is stored.
Sources must NEVER put field values into a raw action.
"""
from __future__ import annotations

import hashlib
import time


# ---------------------------------------------------------------- simulator

SIM_FLOW = [
    # (kind, app, title, url, name, control_type, automation_id, is_password, option)
    ("click", "chrome.exe", "Demo ERP - Login", "https://erp.example.com/login",
     "Username", "EditControl", "user", False, None),
    ("fill", "chrome.exe", "Demo ERP - Login", "https://erp.example.com/login",
     "Username", "EditControl", "user", False, None),
    # password field: must be dropped by sanitize_action
    ("fill", "chrome.exe", "Demo ERP - Login", "https://erp.example.com/login",
     "Password", "EditControl", "pass", True, None),
    ("click", "chrome.exe", "Demo ERP - Login", "https://erp.example.com/login",
     "Sign in", "ButtonControl", "", False, None),
    ("click", "chrome.exe", "Demo ERP - Reports",
     "https://erp.example.com/reports?session=abc#top",
     "Monthly sales", "HyperlinkControl", "", False, None),
    ("select", "chrome.exe", "Demo ERP - Reports", "https://erp.example.com/reports",
     "Branch", "ComboBoxControl", "", False, "Head office"),
    ("click", "chrome.exe", "Demo ERP - Reports", "https://erp.example.com/reports",
     "Export Excel", "ButtonControl", "", False, None),
    ("click", "excel.exe", "Sales.xlsx - Excel", None,
     "Paste", "ButtonControl", "", False, None),
    # out of scope when allow_apps is set
    ("click", "spotify.exe", "Spotify", None,
     "Play", "ButtonControl", "", False, None),
]


class MockActionSource:
    """Replays SIM_FLOW in a loop, one action per poll."""

    def __init__(self):
        self._i = 0

    def poll(self) -> list[dict]:
        kind, app, title, url, name, ctype, aid, is_pw, option = SIM_FLOW[
            self._i % len(SIM_FLOW)]
        self._i += 1
        raw = {"kind": kind, "app": app, "window_title": title,
               "element": {"name": name, "control_type": ctype,
                           "automation_id": aid, "is_password": is_pw}}
        if url:
            raw["url"] = url
        if option:
            raw["option"] = option
        return [raw]


# ---------------------------------------------------------------- windows

VK_LBUTTON = 0x01


class WindowsActionSource:
    """Polls the mouse button and focused element via UI Automation.

    - click: left button press edge -> element under the cursor
    - fill:  when focus leaves an edit control whose value changed while
             focused. The value is compared as an in-memory hash only and
             never returned, logged or written.
    - select: when a combobox's selected item changes, the visible option
             label is reported (UI text, not typed data).
    """

    def __init__(self, capture_url=None):
        try:
            import uiautomation as auto  # noqa: F401
        except ImportError as exc:
            raise RuntimeError(
                "action recording requires Windows: "
                "pip install uiautomation psutil pywin32") from exc
        import ctypes

        self._auto = auto
        self._user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        self._was_down = False
        self._focus = None          # (element dict, value hash, app, title)
        self._capture_url = capture_url
        self._url_cache = (None, None)

    # -- helpers
    def _app_of(self, control) -> tuple[str, str]:
        try:
            top = control.GetTopLevelControl()
        except Exception:
            top = control
        title = getattr(top, "Name", "") or ""
        try:
            import psutil
            import win32process

            _, pid = win32process.GetWindowThreadProcessId(top.NativeWindowHandle)
            return psutil.Process(pid).name(), title
        except Exception:
            return getattr(top, "ClassName", "") or "unknown", title

    @staticmethod
    def _element(control) -> dict:
        try:
            is_pw = bool(control.IsPassword)
        except Exception:
            is_pw = False
        return {
            "name": getattr(control, "Name", "") or "",
            "control_type": getattr(control, "ControlTypeName", "") or "",
            "automation_id": getattr(control, "AutomationId", "") or "",
            "is_password": is_pw,
        }

    @staticmethod
    def _value_hash(control) -> str | None:
        try:
            if control.IsPassword:
                return None
            pattern = control.GetValuePattern()
            value = pattern.Value or ""
        except Exception:
            return None
        digest = hashlib.sha256(value.encode("utf-8", "ignore")).hexdigest()
        del value
        return digest

    def _raw(self, kind, element, app, title) -> dict:
        raw = {"kind": kind, "app": app, "window_title": title, "element": element}
        if self._capture_url:
            # reading the address bar walks the browser's UI tree (slow);
            # reuse the last URL while the window title is unchanged
            if self._url_cache[0] != (app, title):
                url = None
                try:
                    url = self._capture_url(app)
                except Exception:
                    pass
                self._url_cache = ((app, title), url)
            if self._url_cache[1]:
                raw["url"] = self._url_cache[1]
        return raw

    # -- main
    def poll(self) -> list[dict]:
        out: list[dict] = []
        auto = self._auto

        state = self._user32.GetAsyncKeyState(VK_LBUTTON)
        down = bool(state & 0x8000)
        # bit 0 = "pressed since the last call": catches quick clicks that
        # start and end while the previous poll was busy (slow UIA calls)
        if (down and not self._was_down) or (state & 0x0001):
            try:
                ctl = auto.ControlFromCursor()
                if ctl is not None:
                    app, title = self._app_of(ctl)
                    out.append(self._raw("click", self._element(ctl), app, title))
            except Exception:
                pass
        self._was_down = down

        try:
            focused = auto.GetFocusedControl()
        except Exception:
            focused = None
        key = None
        if focused is not None:
            try:
                key = tuple(focused.GetRuntimeId())
            except Exception:
                key = None

        if self._focus and self._focus[0] != key:
            _, prev_ctl, before, app, title = self._focus
            after = self._value_hash(prev_ctl)
            el = self._element(prev_ctl)
            if before is not None and after is not None and after != before:
                kind = "select" if el["control_type"] == "ComboBoxControl" else "fill"
                raw = self._raw(kind, el, app, title)
                if kind == "select":
                    # use the selected LIST ITEM's label, never the edit
                    # value (an editable combobox can hold typed text)
                    try:
                        sel = prev_ctl.GetSelectionPattern().GetSelection()
                        if sel:
                            raw["option"] = sel[0].Name
                    except Exception:
                        pass
                out.append(raw)
            self._focus = None

        if focused is not None and self._focus is None and key is not None:
            ctype = getattr(focused, "ControlTypeName", "")
            if ctype in ("EditControl", "ComboBoxControl", "DocumentControl"):
                app, title = self._app_of(focused)
                self._focus = (key, focused, self._value_hash(focused), app, title)
        return out


def run_source_loop(source, on_raw, interval_sec: float, deadline=None,
                    stop=None) -> None:
    """Poll `source` until deadline (monotonic) or stop() is truthy."""
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            return
        if stop is not None and stop():
            return
        for raw in source.poll():
            on_raw(raw)
        time.sleep(interval_sec)


# ---------------------------------------------------------------- week sim

def simulate_weeks(weeks: int = 2, seed: int = 7, machine_id: str = "SIM-PC") -> list[dict]:
    """Synthetic sanitized action log: two hidden routines + noise.

    Routine A (daily, browser+Excel): sales report export.
    Routine B (3x/week, browser only): approve leave request.
    Noise: random clicks in other pages/apps between and inside days.
    Used by tests and `workforce-agent routines --demo`.
    """
    import random
    from datetime import datetime, timedelta, timezone

    rng = random.Random(seed)

    def act(kind, app, name, ctype="ButtonControl", url=None, option=None):
        a = {"kind": kind, "app": app, "window_title": "",
             "element": {"name": name, "control_type": ctype, "automation_id": ""},
             "machine_id": machine_id}
        if url:
            a["url"] = url
        if option:
            a["option"] = option
        return a

    erp = "https://erp.example.com"
    routine_a = [
        act("click", "chrome.exe", "Reports", "HyperlinkControl", erp + "/home"),
        act("click", "chrome.exe", "Monthly sales", "HyperlinkControl", erp + "/reports"),
        act("select", "chrome.exe", "Branch", "ComboBoxControl", erp + "/reports", "Head office"),
        act("click", "chrome.exe", "Export Excel", "ButtonControl", erp + "/reports"),
        act("click", "excel.exe", "Paste", "ButtonControl"),
        act("click", "excel.exe", "Save", "ButtonControl"),
    ]
    hr = "https://intranet.example.local/hr"
    routine_b = [
        act("click", "msedge.exe", "Leave requests", "HyperlinkControl", hr + "/home"),
        act("click", "msedge.exe", "Pending", "TabItemControl", hr + "/leave"),
        act("click", "msedge.exe", "Open", "ButtonControl", hr + "/leave"),
        act("fill", "msedge.exe", "Comment", "EditControl", hr + "/leave/item"),
        act("click", "msedge.exe", "Approve", "ButtonControl", hr + "/leave/item"),
    ]
    noise_pool = [
        act("click", "chrome.exe", n, "HyperlinkControl", erp + p)
        for n, p in (("Inventory", "/inv"), ("Customers", "/cust"), ("Search", "/search"),
                     ("Help", "/help"), ("Dashboard", "/home"))
    ] + [act("click", "excel.exe", n) for n in ("Sort", "Filter", "Bold", "Undo")]

    out: list[dict] = []
    start = datetime(2026, 11, 2, 1, 30, tzinfo=timezone.utc)  # Monday 08:30 +07
    for day in range(weeks * 7):
        if (start + timedelta(days=day)).weekday() >= 5:
            continue
        t = start + timedelta(days=day, minutes=rng.randint(0, 20))
        blocks = ["A"] + (["B"] if day % 7 in (0, 2, 4) else [])
        blocks += ["N"] * rng.randint(3, 6)
        rng.shuffle(blocks)
        for b in blocks:
            if b == "N":
                seq = rng.sample(noise_pool, rng.randint(1, 4))
            else:
                seq = list(routine_a if b == "A" else routine_b)
                if rng.random() < 0.2:      # occasional detour inside a run
                    seq.insert(rng.randint(1, len(seq) - 1), rng.choice(noise_pool))
            for a in seq:
                t += timedelta(seconds=rng.randint(8, 50))
                rec = dict(a, element=dict(a["element"]))
                rec["ts"] = t.isoformat()
                out.append(rec)
            t += timedelta(minutes=rng.randint(5, 40))
    return out
