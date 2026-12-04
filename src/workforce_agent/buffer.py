"""Local JSONL event buffer with dedupe and retention-based pruning."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

FILE_RE = re.compile(r"events_(\d{4}-\d{2}-\d{2})\.jsonl(\.uploaded)?$")


class EventBuffer:
    def __init__(self, event_dir: str | Path, heartbeat_sec: float = 60.0,
                 retention_days: int = 30):
        self.event_dir = Path(event_dir)
        self.heartbeat_sec = heartbeat_sec
        self.retention_days = retention_days
        self._last_key: tuple | None = None
        self._last_write_ts: float = 0.0

    @staticmethod
    def today_file(event_dir: str | Path, now: datetime | None = None) -> Path:
        now = now or datetime.now(timezone.utc)
        return Path(event_dir) / f"events_{now:%Y-%m-%d}.jsonl"

    def write(self, event: dict, now: datetime | None = None) -> bool:
        """Append event unless it duplicates the previous one within heartbeat.

        Returns True if the event was written.
        """
        now = now or datetime.now()
        key = (event.get("app"), event.get("window_title"))
        import time as _time

        elapsed = now.timestamp() - self._last_write_ts
        if key == self._last_key and elapsed < self.heartbeat_sec:
            return False

        self.event_dir.mkdir(parents=True, exist_ok=True)
        path = self.today_file(self.event_dir, now.astimezone(timezone.utc))
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._last_key = key
        self._last_write_ts = now.timestamp()
        return True

    def prune(self, now: datetime | None = None) -> list[Path]:
        """Delete daily files older than retention_days. Returns removed paths."""
        now = now or datetime.now(timezone.utc)
        cutoff = now - timedelta(days=self.retention_days)
        removed: list[Path] = []
        if not self.event_dir.exists():
            return removed
        for path in sorted(self.event_dir.glob("events_*.jsonl*")):
            m = FILE_RE.search(path.name)
            if not m:
                continue
            try:
                file_date = datetime.strptime(m.group(1), "%Y-%m-%d").replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                continue
            if file_date < cutoff:
                path.unlink()
                removed.append(path)
        return removed