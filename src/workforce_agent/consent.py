"""Consent management — the agent must never run without explicit consent.

PDPA note: consent must be granted by the user on the machine itself,
recorded with timestamp, scope and exclusions, and revocable at any time.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SCOPE = (
    "app name, window title, browser URL (sanitized: no query/fragment),"
    " click/scroll metadata, idle state"
)
DEFAULT_EXCLUSIONS = (
    "keystrokes, password/secure fields, clipboard, audio, screen recording"
)


class ConsentManager:
    def __init__(self, base_dir: str | Path):
        self.base_dir = Path(base_dir)
        self.consent_file = self.base_dir / "consent.json"

    def has_consent(self) -> bool:
        status = self.status()
        return bool(status and status.get("accepted"))

    def grant(self, scope: str = DEFAULT_SCOPE,
              exclusions: str = DEFAULT_EXCLUSIONS) -> dict:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "accepted": True,
            "accepted_at": datetime.now(timezone.utc).isoformat(),
            "scope": scope,
            "exclusions": exclusions,
        }
        self.consent_file.write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return record

    def revoke(self) -> None:
        if self.consent_file.exists():
            record = json.loads(self.consent_file.read_text(encoding="utf-8"))
            record["accepted"] = False
            record["revoked_at"] = datetime.now(timezone.utc).isoformat()
            self.consent_file.write_text(
                json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
            )

    def status(self) -> dict | None:
        if not self.consent_file.exists():
            return None
        try:
            return json.loads(self.consent_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None