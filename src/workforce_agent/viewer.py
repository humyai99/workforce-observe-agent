"""Activity viewer — summarize collected JSONL events as a text report."""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def summarize(files: list[Path]) -> dict:
    app_counts: Counter = Counter()
    windows_by_app: dict[str, Counter] = {}
    url_counts: Counter = Counter()
    first_ts = last_ts = None
    total = 0
    idle_long = 0

    for fp in files:
        with open(fp, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                total += 1
                app = ev.get("app", "unknown")
                app_counts[app] += 1
                windows_by_app.setdefault(app, Counter())[
                    str(ev.get("window_title", ""))[:60]
                ] += 1
                url = ev.get("url")
                if url:
                    url_counts[str(url)[:120]] += 1
                ts = ev.get("ts")
                if ts:
                    first_ts = ts if first_ts is None else min(first_ts, ts)
                    last_ts = ts if last_ts is None else max(last_ts, ts)
                if ev.get("idle_sec", 0) > 300:
                    idle_long += 1

    return {
        "files": len(files),
        "total_events": total,
        "top_apps": app_counts.most_common(15),
        "windows_by_app": {a: c.most_common(3) for a, c in windows_by_app.items()},
        "top_urls": url_counts.most_common(10),
        "first_ts": first_ts,
        "last_ts": last_ts,
        "idle_over_5min": idle_long,
    }


def format_report(summary: dict) -> str:
    lines = [f"=== {summary['files']} file(s), {summary['total_events']} events ===", ""]
    lines.append("Top apps (by event count):")
    for app, count in summary["top_apps"]:
        lines.append(f"  {count:6d}  {app}")

    lines.append("")
    lines.append("Main windows per app:")
    for app, _ in summary["top_apps"][:8]:
        lines.append(f"  [{app}]")
        for title, count in summary["windows_by_app"].get(app, []):
            lines.append(f"      {count:5d}x  {title}")

    if summary["first_ts"] and summary["last_ts"]:
        lines.append("")
        lines.append(f"Period: {summary['first_ts']} -> {summary['last_ts']}")
    if summary.get("top_urls"):
        lines.append("")
        lines.append("Top URLs (browser, sanitized):")
        for url, count in summary["top_urls"]:
            lines.append(f"  {count:6d}  {url}")
    if summary["total_events"]:
        pct = summary["idle_over_5min"] / summary["total_events"] * 100
        lines.append(f"Events idle > 5 min: {summary['idle_over_5min']} ({pct:.1f}%)")
    return "\n".join(lines)


def find_event_files(event_dir: Path) -> list[Path]:
    if not event_dir.exists():
        return []
    # include .uploaded files (renamed after a successful upload) so the
    # viewer still shows data that has already been sent to the server
    return sorted(event_dir.glob("events_*.jsonl*"))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv:
        files = [Path(p) for p in argv]
    else:
        from .cli import default_event_dir

        files = find_event_files(default_event_dir())
    if not files:
        print("No event files found — run the agent first (workforce-agent run)")
        return 1
    print(format_report(summarize(files)))
    return 0