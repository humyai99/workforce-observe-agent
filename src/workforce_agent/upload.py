"""Minimal ingest client — uploads a daily event file to the collector API.

Uses only stdlib (urllib). The token is read from the WORKFORCE_AGENT_TOKEN
environment variable and never logged.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

MAX_RETRIES = 3
BACKOFF_SEC = 2.0


def _read_events(path: Path) -> list[dict]:
    events = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return events


def upload_file(ingest_url: str, machine_id: str, path: str | Path,
                timeout: float = 30.0) -> bool:
    """POST one event file as JSON. Returns True on HTTP 2xx."""
    path = Path(path)
    token = os.environ.get("WORKFORCE_AGENT_TOKEN", "")
    payload = json.dumps(
        {"machine_id": machine_id, "events": _read_events(path)},
        ensure_ascii=False,
    ).encode("utf-8")

    for attempt in range(1, MAX_RETRIES + 1):
        req = urllib.request.Request(
            ingest_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
                "User-Agent": "workforce-observe-agent/0.1",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    return True
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
            print(f"[upload] attempt {attempt}/{MAX_RETRIES} failed: {exc}")
        time.sleep(BACKOFF_SEC * attempt)
    return False