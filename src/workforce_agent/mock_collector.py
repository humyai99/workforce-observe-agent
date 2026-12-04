"""Simulated event source for demos and tests on non-Windows machines.

Produces a realistic cycle of app/window events so the whole pipeline
(consent -> filter -> buffer -> upload -> viewer) can be exercised
end-to-end without the Windows UI Automation collector.
"""
from __future__ import annotations

import random

SCENARIOS = [
    ("excel.exe", "Budget 2027.xlsx - Excel"),
    ("outlook.exe", "Inbox (12) - Siphya Group - Outlook"),
    ("chrome.exe", "Mango ERP - FIN - Google Chrome"),
    ("msedge.exe", "siphyagroup.local - Microsoft Edge"),
    ("WINWORD.EXE", "Proposal-KW-001.docx - Word"),
    ("Teams.exe", "Microsoft Teams"),
    ("Code.exe", "agent.py - Visual Studio Code"),
]


class MockCollector:
    """Cycles through SCENARIOS; occasionally reports a long-idle state."""

    def __init__(self, seed: int | None = None):
        self._rng = random.Random(seed)
        self._i = 0

    def __call__(self) -> dict:
        """Make the instance usable anywhere collect_event() is expected."""
        return self.next_event()

    def next_event(self) -> dict:
        app, title = SCENARIOS[self._i % len(SCENARIOS)]
        self._i += 1
        idle = self._rng.uniform(310, 600) if self._rng.random() < 0.12 else 0.0
        return {
            "app": app,
            "window_title": title,
            "idle_sec": round(idle, 1),
        }