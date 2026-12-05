"""Browser URL capture (phase 1.5) — Chrome/Edge address bar via UIA.

PDPA design: the URL is sanitized BEFORE it touches disk or the wire:
- only http/https schemes survive (file://, chrome://, javascript: dropped)
- userinfo (user:***@host) is stripped
- query string and fragment are ALWAYS stripped — they routinely carry
  session tokens, share keys and other PII
- path and total length are capped

The UIA capture itself is Windows-only and fully guarded: on any failure
(other OS, missing deps, locale differences, busy browser) it returns
None and the pipeline continues without the url field.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

BROWSER_APPS = {"chrome.exe", "msedge.exe"}
MAX_PATH_LEN = 160
MAX_URL_LEN = 300

# Address bar locator fallback chain. Edge exposes a stable AutomationId;
# Chrome's omnibox has none, so match by localized Name (EN + TH).
_ADDRESS_BAR = (
    {"AutomationId": "SearchBoxTextBox"},          # Edge (any locale)
    {"Name": "Address and search bar"},            # Chrome (EN UI)
    {"Name": "ที่อยู่ที่ระบุและค้นหา"},      # Chrome (TH UI)
)


def is_browser_app(app: str) -> bool:
    return str(app or "").lower() in BROWSER_APPS


def sanitize_url(raw) -> str | None:
    """Normalize an address-bar value; strip everything sensitive.

    Returns the sanitized URL string, or None when the value is not a
    usable web address (search words, local files, non-http schemes).
    """
    if not raw:
        return None
    text = str(raw).strip()
    if not text or " " in text:  # bare search words, not an address
        return None
    if "://" not in text:
        text = "https://" + text  # omnibox often shows scheme-less hosts
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None  # file://, javascript:, chrome:// ... all dropped
    host = (parts.hostname or "").lower()
    if not host:
        return None
    if "." not in host and host != "localhost":
        return None
    # rebuild netloc from hostname+port: drops userinfo AND normalizes case
    # (parts.netloc keeps the original casing, hostname does not)
    netloc = host + (f":{parts.port}" if parts.port else "")
    path = parts.path[:MAX_PATH_LEN]          # query + fragment never kept
    url = f"{parts.scheme}://{netloc}{path}"
    return url[:MAX_URL_LEN] or None


def capture_url() -> str | None:
    """Read the foreground browser's address bar and sanitize it.

    Never raises — returns None on any failure so the collector loop
    keeps running.
    """
    if os.name != "nt":
        return None
    try:
        import uiautomation as auto
    except ImportError:
        return None
    try:
        win = auto.GetForegroundControl()
        if win is None:
            return None
        for locator in _ADDRESS_BAR:
            edit = win.EditControl(searchDepth=12, **locator)
            if not edit.Exists(0):
                continue
            pattern = edit.GetValuePattern()
            if pattern is None:
                continue
            url = sanitize_url(pattern.Value)
            if url:
                return url
        return None
    except Exception:
        return None


def capture_url_for_app(app: str) -> str | None:
    """Capture only when the given app is a supported browser."""
    if not is_browser_app(app):
        return None
    return capture_url()