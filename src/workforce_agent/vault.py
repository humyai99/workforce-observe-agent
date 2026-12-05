"""Local credential vault — short-lived per-task grants, secrets never logged.

Pilot-grade local store: JSON file with chmod 0600. Production must move to a
real secret manager (HashiCorp Vault / cloud KMS / OS keyring); this module
defines the interface contract that the rest of phase 3 relies on:

- secrets are stored by name and never appear in logs, plans, or run records
- the runner only ever sees credential references ("credential:<name>")
- grants are time-limited and bound to a task id (issue -> resolve -> expire)
- resolve() raises on expired/unknown grants; callers must not log its result
"""
from __future__ import annotations

import json
import os
import secrets as _secrets
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path


class VaultError(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Vault:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    # ------------------------------------------------------------ storage

    def _load(self) -> dict:
        if not self.path.exists():
            return {"secrets": {}, "grants": {}}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise VaultError(f"vault file corrupted: {self.path}") from exc

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.chmod(0o600)          # owner-only; best effort on Windows
        tmp.replace(self.path)

    # ------------------------------------------------------------ secrets

    def store(self, name: str, value: str) -> None:
        if not name or not value:
            raise VaultError("name and value required")
        data = self._load()
        data["secrets"][name] = {"value": value, "created_at": _now().isoformat()}
        self._save(data)

    def names(self) -> list[str]:
        return sorted(self._load()["secrets"].keys())

    def redact(self, text: str) -> str:
        """Replace every stored secret value with a placeholder."""
        out = str(text)
        for rec in self._load()["secrets"].values():
            if rec.get("value"):
                out = out.replace(rec["value"], "[redacted]")
        return out

    # ------------------------------------------------------------ grants

    def issue(self, name: str, task_id: str, ttl_sec: float = 300.0) -> str:
        """Issue a short-lived grant; returns a reference id (not the secret)."""
        data = self._load()
        if name not in data["secrets"]:
            raise VaultError(f"no such credential: {name}")
        if not task_id:
            raise VaultError("task_id required (grants are per-task)")
        grant_id = "cr-" + _secrets.token_hex(8)
        data["grants"][grant_id] = {
            "name": name,
            "task_id": task_id,
            "created_at": _now().isoformat(),
            "expires_at": (_now() + timedelta(seconds=max(0.0, ttl_sec))).isoformat(),
        }
        self._save(data)
        return grant_id

    def resolve(self, grant_id: str) -> str:
        """Return the secret for a valid grant. NEVER log the result."""
        data = self._load()
        grant = data["grants"].get(grant_id)
        if grant is None:
            raise VaultError("unknown grant")
        expires = datetime.fromisoformat(grant["expires_at"])
        if expires <= _now():
            del data["grants"][grant_id]
            self._save(data)
            raise VaultError("grant expired")
        secret = data["secrets"].get(grant["name"])
        if secret is None:
            raise VaultError("credential removed")
        return secret["value"]

    def grant_info(self, grant_id: str) -> dict | None:
        grant = self._load()["grants"].get(grant_id)
        return dict(grant) if grant else None

    def prune(self) -> int:
        """Delete expired grants. Returns the number removed."""
        data = self._load()
        now = _now()
        expired = [gid for gid, g in data["grants"].items()
                   if datetime.fromisoformat(g["expires_at"]) <= now]
        for gid in expired:
            del data["grants"][gid]
        if expired:
            self._save(data)
        return len(expired)


def default_vault_path() -> Path:
    from .cli import default_base_dir
    return default_base_dir() / "vault.json"