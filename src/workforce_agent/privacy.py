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

# ---------------------------------------------------------------- PII scrub

import re as _re

_EMAIL = _re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DIGIT_RUN = _re.compile(r"(?<!\d)(?:\d[ -]?){8,18}\d(?!\d)")
_TH_PHONE = _re.compile(r"(?<!\d)(?:\+66[ -]?|0)(?:\d[ -]?){8}\d(?!\d)")


def _thai_id_ok(d: str) -> bool:
    if len(d) != 13:
        return False
    s = sum(int(d[i]) * (13 - i) for i in range(12))
    return (11 - s % 11) % 10 == int(d[12])


def _luhn_ok(d: str) -> bool:
    if not 13 <= len(d) <= 19:
        return False
    total = 0
    for i, ch in enumerate(reversed(d)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def scrub_pii(text: str) -> str:
    """Built-in, dependency-free PII masking (always on).

    Masks e-mail addresses, Thai national IDs (checksum-verified), payment
    card numbers (Luhn), Thai phone numbers. Ordinary numbers such as
    years, invoice numbers or file versions are left alone.
    """
    if not text:
        return text
    out = _EMAIL.sub("<EMAIL>", str(text))

    def digits(m):
        d = _re.sub(r"\D", "", m.group(0))
        if _thai_id_ok(d):
            return "<TH_ID>"
        if _luhn_ok(d):
            return "<CARD>"
        return m.group(0)

    out = _DIGIT_RUN.sub(digits, out)
    out = _TH_PHONE.sub("<PHONE>", out)
    return out


class PresidioTitleScrubber:
    """Optional extra layer via openadapt-privacy (Microsoft Presidio, MIT).

    Strong on English names/e-mails/phones but over-redacts Thai text (a
    whole Thai title can become <PERSON>), so it is applied to window
    titles only and is off by default (config: pii_scrubber: presidio).
    """

    def __init__(self):
        from openadapt_privacy import PresidioScrubbingProvider  # optional
        self._p = PresidioScrubbingProvider()

    def __call__(self, text: str) -> str:
        try:
            return self._p.scrub_text(text)
        except Exception:
            return "[redacted]"   # fail closed: never store unscrubbed text


def make_title_scrubber(name: str = ""):
    """Return text->text for window titles. 'presidio' adds the optional layer."""
    if name == "presidio":
        extra = PresidioTitleScrubber()
        return lambda t: extra(scrub_pii(t))
    return scrub_pii
