"""Simulated event source for demos and tests on non-Windows machines.

Produces a realistic cycle of app/window events so the whole pipeline
(consent -> filter -> buffer -> upload -> viewer) can be exercised
end-to-end without the Windows UI Automation collector.

Browser scenarios carry a URL with a query token on purpose — the mock
sanitizes it (query/fragment stripped) before returning, proving the
sanitize-before-disk rule without needing a real browser.
"""
from __future__ import annotations

import random

from .url_capture import sanitize_url

SCENARIOS = [
    ("excel.exe", "Budget 2027.xlsx - Excel", None),
    ("outlook.exe", "Inbox (12) - Example Co - Outlook", None),
    ("chrome.exe", "Demo ERP - FIN - Google Chrome",
     "https://erp.example.com/FIN/dashboard?session=***"),
    ("msedge.exe", "intranet.example.local - Microsoft Edge",
     "https://intranet.example.local/it/helpdesk"),
    ("WINWORD.EXE", "Proposal-KW-001.docx - Word", None),
    ("Teams.exe", "Microsoft Teams", None),
    ("Code.exe", "agent.py - Visual Studio Code", None),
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
        app, title, raw_url = SCENARIOS[self._i % len(SCENARIOS)]
        self._i += 1
        idle = self._rng.uniform(310, 600) if self._rng.random() < 0.12 else 0.0
        event = {
            "app": app,
            "window_title": title,
            "idle_sec": round(idle, 1),
        }
        url = sanitize_url(raw_url) if raw_url else None
        if url:
            event["url"] = url
        return event