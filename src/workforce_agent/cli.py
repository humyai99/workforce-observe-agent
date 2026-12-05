"""Command-line interface: run / view / consent / prune / upload."""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def default_base_dir() -> Path:
    env = os.environ.get("WORKFORCE_AGENT_HOME")
    if env:
        return Path(env)
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
    else:
        base = Path.home()
    return base / "WorkforceAgent"


def default_event_dir() -> Path:
    return default_base_dir() / "events"


def cmd_run(args) -> int:
    from .buffer import EventBuffer
    from .config import load_config
    from .consent import ConsentManager
    from .privacy import PrivacyFilter, is_sensitive_text
    from .url_capture import capture_url_for_app

    cfg = load_config(args.config)
    consent = ConsentManager(default_base_dir())
    if not consent.has_consent():
        print("No consent recorded. Ask the user to run: workforce-agent consent --grant")
        return 1

    if getattr(args, "simulate", False):
        from .mock_collector import MockCollector

        collector = MockCollector()
    else:
        from .collector import collect_event

        collector = collect_event

    flt = PrivacyFilter(cfg.deny_apps)
    buf = EventBuffer(default_event_dir(), cfg.heartbeat_sec, cfg.retention_days)
    removed = buf.prune()
    for p in removed:
        print(f"[prune] removed expired file {p.name}")

    mode = "simulate" if getattr(args, "simulate", False) else "collect"
    print(f"[{mode}] Writing to {default_event_dir()} every {cfg.poll_interval_sec}s "
          f"(heartbeat {cfg.heartbeat_sec}s). Ctrl+C to stop.")
    deadline = None
    if getattr(args, "duration_sec", 0):
        deadline = time.monotonic() + args.duration_sec

    while True:
        if deadline is not None and time.monotonic() >= deadline:
            print("Done (--duration-sec reached).")
            return 0
        try:
            ev = collector()
            if ev:
                ev["ts"] = datetime.now(timezone.utc).isoformat()
                ev["machine_id"] = cfg.machine_id
                if cfg.capture_browser_url:
                    # phase 1.5: sanitized browser URL, never raises;
                    # drop it entirely if the path still looks sensitive
                    url = capture_url_for_app(str(ev.get("app", "")))
                    if url and not is_sensitive_text(url):
                        ev["url"] = url
                if flt.allow_event(ev):
                    buf.write(ev)
        except KeyboardInterrupt:
            print("\nStopped.")
            return 0
        except Exception as exc:  # keep the loop alive on transient errors
            print(f"[warn] {exc}", file=sys.stderr)
        time.sleep(cfg.poll_interval_sec)


def cmd_consent(args) -> int:
    from .consent import ConsentManager

    cm = ConsentManager(default_base_dir())
    if args.revoke:
        cm.revoke()
        print("Consent revoked. The agent will refuse to run.")
        return 0
    if args.grant:
        record = cm.grant()
        print(f"Consent granted at {record['accepted_at']}")
        print(f"  scope:      {record['scope']}")
        print(f"  exclusions: {record['exclusions']}")
        return 0
    status = cm.status()
    if status:
        print(status)
    else:
        print("No consent recorded yet.")
    return 0


def cmd_prune(args) -> int:
    from .buffer import EventBuffer

    buf = EventBuffer(default_event_dir(), retention_days=args.retention_days)
    removed = buf.prune()
    print(f"Removed {len(removed)} expired file(s).")
    return 0


def cmd_upload(args) -> int:
    from .config import load_config
    from .upload import upload_file

    cfg = load_config(args.config)
    if not cfg.ingest_url:
        print("ingest_url is empty in config — nothing to upload (local-only mode).")
        return 1
    files = sorted(default_event_dir().glob("events_*.jsonl"))
    if not files:
        print("No event files to upload.")
        return 1
    ok = 0
    for path in files:
        if upload_file(cfg.ingest_url, cfg.machine_id, path):
            print(f"[upload] {path.name} OK")
            path.rename(path.with_suffix(".jsonl.uploaded"))
            ok += 1
        else:
            print(f"[upload] {path.name} FAILED (kept for retry)")
    return 0 if ok == len(files) else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="workforce-agent",
        description="Privacy-first endpoint observation agent (observe -> learn -> automate)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="collect activity metadata (Windows)")
    p_run.add_argument("--config", default="config.yaml")
    p_run.add_argument("--simulate", action="store_true",
                       help="use the mock collector instead of Windows UIA "
                            "(demo/testing on any OS)")
    p_run.add_argument("--duration-sec", type=float, default=0,
                       help="stop automatically after N seconds (0 = run forever)")
    p_run.set_defaults(func=cmd_run)

    p_view = sub.add_parser("view", help="summarize collected events")
    p_view.add_argument("files", nargs="*", help="event files (default: local dir)")
    p_view.set_defaults(func=lambda args: _view_main(args))

    p_consent = sub.add_parser("consent", help="manage user consent record")
    g = p_consent.add_mutually_exclusive_group()
    g.add_argument("--grant", action="store_true")
    g.add_argument("--revoke", action="store_true")
    p_consent.set_defaults(func=cmd_consent)

    p_prune = sub.add_parser("prune", help="delete expired event files")
    p_prune.add_argument("--retention-days", type=int, default=30)
    p_prune.set_defaults(func=cmd_prune)

    p_up = sub.add_parser("upload", help="upload event files to the ingest API")
    p_up.add_argument("--config", default="config.yaml")
    p_up.set_defaults(func=cmd_upload)

    args = parser.parse_args(argv)
    return args.func(args)


def _view_main(args) -> int:
    from . import viewer

    if args.files:
        return viewer.main(args.files)
    return viewer.main([])


if __name__ == "__main__":
    sys.exit(main())