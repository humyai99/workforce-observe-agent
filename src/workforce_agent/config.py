"""Config loading and validation."""
from __future__ import annotations

import platform
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Config:
    poll_interval_sec: float = 2.0
    heartbeat_sec: float = 60.0
    retention_days: int = 30
    deny_apps: list[str] = field(default_factory=list)
    machine_id: str = ""
    ingest_url: str = ""
    capture_browser_url: bool = False  # phase 1.5 — Chrome/Edge address bar
    # auto action recording: only these apps (empty = every app not denied)
    allow_apps: list[str] = field(default_factory=list)
    record_poll_ms: int = 100
    pii_scrubber: str = ""   # "" = built-in only, "presidio" = + openadapt-privacy


def load_config(path: str | Path) -> Config:
    """Load YAML config with defaults; raise on invalid values."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"config not found: {path}")
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    cfg = Config()
    cfg.poll_interval_sec = float(raw.get("poll_interval_sec", cfg.poll_interval_sec))
    cfg.heartbeat_sec = float(raw.get("heartbeat_sec", cfg.heartbeat_sec))
    cfg.retention_days = int(raw.get("retention_days", cfg.retention_days))
    cfg.deny_apps = [str(a) for a in (raw.get("deny_apps") or [])]
    cfg.machine_id = str(raw.get("machine_id") or platform.node())
    cfg.ingest_url = str(raw.get("ingest_url") or "")
    cfg.capture_browser_url = bool(raw.get("capture_browser_url", False))
    cfg.allow_apps = [str(a) for a in (raw.get("allow_apps") or [])]
    cfg.record_poll_ms = int(raw.get("record_poll_ms", cfg.record_poll_ms))
    cfg.pii_scrubber = str(raw.get("pii_scrubber") or "")
    if cfg.pii_scrubber not in ("", "presidio"):
        raise ValueError("pii_scrubber must be empty or 'presidio'")

    if cfg.poll_interval_sec <= 0:
        raise ValueError("poll_interval_sec must be > 0")
    if cfg.heartbeat_sec <= 0:
        raise ValueError("heartbeat_sec must be > 0")
    if not 20 <= cfg.record_poll_ms <= 2000:
        raise ValueError("record_poll_ms must be within [20, 2000]")
    if cfg.retention_days <= 0:
        raise ValueError("retention_days must be > 0")
    return cfg