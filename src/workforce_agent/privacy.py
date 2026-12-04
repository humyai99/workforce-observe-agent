"""Privacy filter — deny-list and sensitive-content detection.

Design rule: filtering happens BEFORE anything leaves the machine.
The collector never sees keystrokes; sensitive windows are dropped entirely.
"""
from __future__ import annotations

SENSITIVE_KEYWORDS = (
    "password", "passwd", "pwd", "รหัสผ่าน",
    "otp", "one-time", "one time password",
    "credit card", "บัตรเครดิต",
    "ssn", "national id", "เลขบัตรประชาชน",
    "secret", "token",
)


def is_sensitive_text(text: str) -> bool:
    """True if the text mentions credentials or sensitive data categories."""
    t = (text or "").lower()
    return any(word in t for word in SENSITIVE_KEYWORDS)


class PrivacyFilter:
    def __init__(self, deny_apps: list[str] | None = None):
        self.deny_apps = {a.lower() for a in (deny_apps or [])}

    def allow_event(self, event: dict) -> bool:
        """Return False if the event must NOT be stored/uploaded."""
        app = str(event.get("app", "")).lower()
        if app in self.deny_apps:
            return False
        if is_sensitive_text(str(event.get("window_title", ""))):
            return False
        return True

    @staticmethod
    def scrub_title(title: str) -> str:
        """Mask a title for display/logging when it may contain sensitive data."""
        if is_sensitive_text(title):
            return "[redacted]"
        return title