"""Optional integration status — OpenAdapt / Robidium / local crypto.

What was adopted from where (see docs/integrations.md):

- OpenAdapt (pip package ``openadapt``, MIT license, Python >=3.11 but the
  full execution stack is pinned upstream to <3.13): its core verification
  concepts — read-back evidence, signed run receipts, duplicate-submit
  guards — are reimplemented natively in ``verified.py`` so they work on
  every supported Python version without heavy dependencies. When the real
  openadapt stack IS installed (Python 3.11/3.12 environments) it can be
  used alongside for record/compile/replay of GUI sessions.
- Robidium (research tool, University of Tartu, Apache-2.0, Java): its
  routine-discovery method (UI logs -> frequent sequences -> automatability
  assessment -> non-redundant candidates) is adapted into
  ``miner.discover_routines``. No runtime dependency — pure Python.

This module only reports availability; nothing here is required at runtime.
"""
from __future__ import annotations

import sys

# upstream openadapt-flow / openadapt-verify require Python <3.13
_FULL_STACK = ((3, 11), (3, 13))


def _module_version(name: str):
    try:
        mod = __import__(name)
    except ImportError:
        return None
    return getattr(mod, "__version__", None) or "installed"


def status() -> list[dict]:
    """One row per integration: name, version (or None), note."""
    items: list[dict] = []

    pw = _module_version("playwright")
    items.append({
        "name": "playwright",
        "version": pw,
        "note": "browser executor backend (pip install playwright && "
                "playwright install chromium)" if not pw
                else "browser executor backend ready",
    })

    crypto = _module_version("cryptography")
    items.append({
        "name": "cryptography",
        "version": crypto,
        "note": "Ed25519-signed run receipts (verified.py) enabled" if crypto
                else "receipts fall back to unsigned SHA-256 hash chain",
    })

    oa = (_module_version("openadapt_flow")
          or _module_version("openadapt")
          or _module_version("openadapt_verify")
          or _module_version("openadapt_kernel"))
    py_minor = sys.version_info[:2]
    # explicit tuple compare (readability)
    py_ok = _FULL_STACK[0] <= py_minor < _FULL_STACK[1]
    if oa:
        note = "openadapt execution layer installed — usable alongside " \
               "the native verified layer (record/compile/replay)"
    elif py_ok:
        note = ("not installed — pip install openadapt (Python 3.11/3.12 "
                "only for the full stack)")
    else:
        note = ("not installable here: this Python is >=3.13 (upstream pins "
                "the full stack to <3.13) — the native verified.py layer "
                "covers the same core concepts")
    items.append({"name": "openadapt", "version": oa, "note": note})

    items.append({
        "name": "robidium-method",
        "version": "built-in",
        "note": "Robidium-style routine discovery is native in the miner "
                "(workforce-miner routines) — no external runtime needed",
    })
    return items