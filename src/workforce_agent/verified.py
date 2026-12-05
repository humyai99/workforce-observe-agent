"""Verification layer (phase 3.5) — concepts adopted from OpenAdapt (MIT).

Borrowed from OpenAdapt (github.com/OpenAdaptAI/OpenAdapt, MIT license) and
reimplemented here with stdlib only, so it runs on every Python version the
agent supports (upstream pins its full stack to Python <3.13):

- commit-boundary verification: after a write action, read the observable
  evidence back from the page instead of trusting "no exception raised";
  an unverified write fails the run ("stop instead of guessing")
- signed receipts: every executed run appends a chain-signed audit receipt
  (SHA-256 hash chain; Ed25519 signature when `cryptography` is installed)
  so runs.jsonl / receipts cannot be silently edited afterwards
- duplicate-submit guard: before a click whose action carries a
  "success_marker", check whether the marker already exists — if the write
  already happened, skip instead of submitting twice

Evidence-method vocabulary (same stamps OpenAdapt uses on its receipts):
    same_screen | reopened | separate_session | system_of_record | caller_check

PDPA note: receipts contain only the sanitized audit records the executor
already writes (kinds, selectors, vault NAMES — never secret values), and
the Ed25519 private key file is chmod 0600 next to the receipts.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

EVIDENCE_METHODS = (
    "same_screen", "reopened", "separate_session",
    "system_of_record", "caller_check",
)

GENESIS = "GENESIS"


# ------------------------------------------------------------ spec fields

def validate_verification_fields(act: dict) -> None:
    """Validate the optional 'verify' / 'success_marker' fields of an action.

    Raises ValueError on a malformed spec — same contract as
    runner.validate_action (design-time refusal, never a surprise at run time).
    """
    verify = act.get("verify")
    if verify is not None:
        if not isinstance(verify, dict):
            raise ValueError("'verify' must be an object "
                             "{'selector' | 'text', 'evidence'?}")
        sel = str(verify.get("selector") or "").strip()
        text = str(verify.get("text") or "").strip()
        if not sel and not text:
            raise ValueError("'verify' needs a 'selector' or a 'text' to read back")
        method = str(verify.get("evidence") or "same_screen").strip()
        if method not in EVIDENCE_METHODS:
            raise ValueError(
                f"'verify.evidence' must be one of {EVIDENCE_METHODS}")
    marker = act.get("success_marker")
    if marker is not None:
        if not isinstance(marker, str) or not marker.strip():
            raise ValueError("'success_marker' must be a non-empty string "
                             "(selector or text proving the write landed)")


# ------------------------------------------------------------ read-back

def _selector_present(page, selector: str) -> bool:
    try:
        if page.locator(selector).count() > 0:
            return True
    except Exception:
        pass
    try:
        return page.query_selector(selector) is not None
    except Exception:
        return False


def _text_present(page, text: str) -> bool:
    try:
        return text in page.content()
    except Exception:
        return False


def observe_readback(page, verify: dict) -> dict:
    """Post-action read-back check. Never raises on a missing marker —
    returns observed=False and lets the caller decide (fail the run)."""
    sel = str(verify.get("selector") or "").strip()
    text = str(verify.get("text") or "").strip()
    method = str(verify.get("evidence") or "same_screen").strip()
    observed = False
    check = ""
    try:
        if sel:
            observed = _selector_present(page, sel)
            check = f"selector {sel!r}"
        elif text:
            observed = _text_present(page, text)
            check = f"text {text!r}"
    except Exception:
        observed = False
        check = "read-back check errored"
    return {"method": method, "check": check, "observed": bool(observed)}


def marker_present(page, marker: str) -> bool:
    """Duplicate-submit guard probe: has the write already landed?

    The marker is tried as a CSS selector first; when it does not look like
    a selector (no '#', '.', '[', '>' characters) a text containment check
    is used as a fallback.
    """
    marker = str(marker or "").strip()
    if not marker:
        return False
    if _selector_present(page, marker):
        return True
    if not any(ch in marker for ch in "#.[]>"):
        return _text_present(page, marker)
    return False


# ------------------------------------------------------------ receipts

def _canonical(rec: dict) -> bytes:
    return json.dumps(rec, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _chain_hash(prev_hash: str, rec: dict) -> str:
    return hashlib.sha256(prev_hash.encode("utf-8") + _canonical(rec)).hexdigest()


class ReceiptChain:
    """Append-only, chain-signed audit receipts for executed runs.

    Storage: one JSON object per line in ``receipts.jsonl``. Each receipt
    carries ``prev_hash`` and ``chain_hash`` (SHA-256 over the previous hash
    plus the canonical receipt). When ``cryptography`` is importable a local
    Ed25519 key (PEM, chmod 0600, created on first use) signs every receipt
    and its public key is embedded so third parties can verify offline.
    """

    def __init__(self, path):
        self.path = Path(path)

    # -- key handling (optional Ed25519 layer)
    def _key_pair(self):
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import (
                Ed25519PrivateKey)
            from cryptography.hazmat.primitives import serialization
        except ImportError:
            return None
        key_path = self.path.with_name(self.path.stem + ".key")
        try:
            if key_path.exists():
                private = serialization.load_pem_private_key(
                    key_path.read_bytes(), password=None)
            else:
                private = Ed25519PrivateKey.generate()
                key_path.write_bytes(private.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.PKCS8,
                    encryption_algorithm=serialization.NoEncryption()))
                try:
                    os.chmod(key_path, 0o600)
                except OSError:
                    pass
            public_der = private.public_key().public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo)
            return private, base64.b64encode(public_der).decode("ascii")
        except Exception:
            return None  # unreadable/corrupt key file -> unsigned mode

    # -- read
    def _lines(self) -> list[str]:
        if not self.path.exists():
            return []
        return [ln for ln in self.path.read_text(encoding="utf-8").splitlines()
                if ln.strip()]

    def head(self) -> dict | None:
        lines = self._lines()
        if not lines:
            return None
        try:
            return json.loads(lines[-1])
        except json.JSONDecodeError:
            return None

    # -- write
    def append(self, record: dict) -> dict:
        prev = self.head()
        receipt = dict(record)
        receipt["prev_hash"] = prev["chain_hash"] if prev else GENESIS
        receipt["recorded_at"] = datetime.now(timezone.utc).isoformat()
        receipt["chain_hash"] = _chain_hash(receipt["prev_hash"], receipt)
        pair = self._key_pair()
        if pair is not None:
            private, pub_b64 = pair
            receipt["signature"] = private.sign(
                receipt["chain_hash"].encode("utf-8")).hex()
            receipt["pub_key"] = pub_b64
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n")
        return receipt

    # -- verify
    def verify_chain(self) -> dict:
        """Recompute the whole chain. Returns a report dict; ok=False means
        the receipts file was edited, truncated or corrupted at ``broken_at``."""
        prev_hash = GENESIS
        signed = 0
        lines = self._lines()
        for i, line in enumerate(lines):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                return {"ok": False, "entries": i, "broken_at": i,
                        "signed": signed, "reason": "unparseable line"}
            stored_hash = rec.pop("chain_hash", None)
            stored_sig = rec.pop("signature", None)
            stored_pub = rec.pop("pub_key", None)
            if rec.get("prev_hash") != prev_hash:
                return {"ok": False, "entries": i + 1, "broken_at": i,
                        "signed": signed, "reason": "prev_hash mismatch"}
            expect = _chain_hash(prev_hash, rec)
            if expect != stored_hash:
                return {"ok": False, "entries": i + 1, "broken_at": i,
                        "signed": signed, "reason": "chain_hash mismatch"}
            if stored_sig and stored_pub:
                try:
                    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
                        Ed25519PublicKey)
                    from cryptography.hazmat.primitives import serialization
                    pub = serialization.load_der_public_key(
                        base64.b64decode(stored_pub))
                    pub.verify(bytes.fromhex(stored_sig),
                               expect.encode("utf-8"))
                    signed += 1
                except Exception:
                    return {"ok": False, "entries": i + 1, "broken_at": i,
                            "signed": signed, "reason": "bad signature"}
            prev_hash = expect
        return {"ok": True, "entries": len(lines), "broken_at": None,
                "signed": signed}