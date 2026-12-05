"""Windows activity collector (UI Automation).

Imports uiautomation lazily so the rest of the package (privacy, buffer,
viewer, upload, tests) stays importable and testable on any OS.
"""
from __future__ import annotations

import ctypes


def get_idle_seconds() -> float:
    """Seconds since last keyboard/mouse input (Windows). 0.0 elsewhere."""
    try:

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(lii)
        ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii))  # type: ignore[attr-defined]
        millis = ctypes.windll.kernel32.GetTickCount() - lii.dwTime  # type: ignore[attr-defined]
        return max(0.0, millis / 1000.0)
    except Exception:
        return 0.0


def collect_event() -> dict | None:
    """Capture the current foreground window as an event dict.

    Returns None when there is no foreground window.
    Raises RuntimeError when required Windows-only deps are missing.
    """
    try:
        import uiautomation as auto
    except ImportError as exc:
        raise RuntimeError(
            "collector requires Windows: pip install uiautomation psutil pywin32"
        ) from exc

    # GetForegroundWindow() returns a raw HWND (int) — we need the Control
    # wrapper for .Name/.ClassName/.NativeWindowHandle (GetForegroundControl).
    win = auto.GetForegroundControl()
    if win is None:
        return None

    title = win.Name or ""
    app = ""
    try:
        import win32process
        import psutil

        _, pid = win32process.GetWindowThreadProcessId(win.NativeWindowHandle)
        app = psutil.Process(pid).name()
    except Exception:
        app = win.ClassName or "unknown"

    return {
        "app": app,
        "window_title": title,
        "idle_sec": round(get_idle_seconds(), 1),
    }