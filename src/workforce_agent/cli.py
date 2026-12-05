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
    from .privacy import PrivacyFilter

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

    try:
        collect_loop(cfg, collector, flt, buf, deadline=deadline)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0
    if deadline is not None:
        print("Done (--duration-sec reached).")
    return 0


def collect_loop(cfg, collector, flt, buf, deadline=None, stop=None,
                 paused=None) -> None:
    """Sample activity until deadline (monotonic) or stop() / paused() say so."""
    from .privacy import is_sensitive_text, make_title_scrubber
    from .url_capture import capture_url_for_app

    scrub = make_title_scrubber(getattr(cfg, "pii_scrubber", ""))
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            return
        if stop is not None and stop():
            return
        if paused is not None and paused():
            time.sleep(cfg.poll_interval_sec)
            continue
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
                    ev["window_title"] = scrub(str(ev.get("window_title", "")))
                    buf.write(ev)
        except Exception as exc:  # keep the loop alive on transient errors
            print(f"[warn] {exc}", file=sys.stderr)
        time.sleep(cfg.poll_interval_sec)


def default_action_dir() -> Path:
    return default_base_dir() / "actions"


def cmd_record(args) -> int:
    """Auto-record UI actions (click / fill / select) in allowed apps."""
    from .action_source import MockActionSource, run_source_loop
    from .config import load_config
    from .consent import ConsentManager
    from .indicator import make_indicator
    from .recorder import ActionLog, AppScope, PauseControl, sanitize_action

    cfg = load_config(args.config)
    consent = ConsentManager(default_base_dir())
    if not consent.has_action_consent():
        print("No action-recording consent. Ask the user to run: "
              "workforce-agent consent --grant --with-actions")
        return 1

    if args.simulate:
        source = MockActionSource()
    else:
        from .action_source import WindowsActionSource
        from .url_capture import capture_url_for_app

        try:
            source = WindowsActionSource(
                capture_url=capture_url_for_app if cfg.capture_browser_url else None)
        except RuntimeError as exc:
            print(f"[error] {exc}")
            return 1

    scope = AppScope(cfg.allow_apps, cfg.deny_apps)
    log = ActionLog(default_action_dir(), cfg.retention_days)
    for p in log.prune():
        print(f"[prune] removed expired file {p.name}")
    pause = PauseControl(default_base_dir())
    indicator = make_indicator(pause, prefer_tray=not args.simulate)
    indicator.start()
    scope_txt = ", ".join(cfg.allow_apps) if cfg.allow_apps else "all apps not denied"
    print(f"[record] scope: {scope_txt} -> {default_action_dir()}")

    counts = {"stored": 0, "dropped": 0, "paused": 0}

    def on_raw(raw: dict) -> None:
        if not consent.has_action_consent():
            raise SystemExit("consent revoked — stopping")
        if pause.is_paused():
            counts["paused"] += 1
            indicator.update(True)
            return
        indicator.update(False)
        rec = sanitize_action(raw, scope)
        if rec is None:
            counts["dropped"] += 1
            return
        rec["ts"] = datetime.now(timezone.utc).isoformat()
        rec["machine_id"] = cfg.machine_id
        log.write(rec)
        counts["stored"] += 1

    interval = args.sim_interval if args.simulate else cfg.record_poll_ms / 1000.0
    deadline = time.monotonic() + args.duration_sec if args.duration_sec else None
    try:
        run_source_loop(source, on_raw, interval, deadline,
                        stop=lambda: indicator.stopped)
    except KeyboardInterrupt:
        print("\nStopped.")
    except SystemExit as exc:
        print(f"[record] {exc}")
    finally:
        indicator.stop()
    print(f"[record] stored={counts['stored']} dropped={counts['dropped']} "
          f"paused={counts['paused']}")
    return 0


def cmd_pause(args) -> int:
    from .recorder import PauseControl

    rec = PauseControl(default_base_dir()).pause(args.minutes or None)
    print(f"Recording paused until {rec['until'] or 'resume'}.")
    return 0


def cmd_resume(args) -> int:
    from .recorder import PauseControl

    PauseControl(default_base_dir()).resume()
    print("Recording resumed.")
    return 0


def cmd_export_spec(args) -> int:
    """Turn recorded actions into a `workforce-runner design` spec."""
    import json

    from .config import load_config
    from .recorder import ActionLog, actions_to_spec, split_sessions

    cfg = load_config(args.config)
    log = ActionLog(default_action_dir())
    files = [Path(f) for f in args.files] if args.files else None
    sessions = split_sessions(log.read(files), gap_sec=args.gap_min * 60)
    if not sessions:
        print("No recorded actions.")
        return 1
    if args.list:
        for i, s in enumerate(sessions, 1):
            apps = sorted({a.get("app") for a in s})
            print(f"  {i:>3}. {s[0]['ts'][:19]} -> {s[-1]['ts'][:19]}  "
                  f"actions={len(s):<4} apps={','.join(apps)}")
        return 0
    idx = args.session if args.session else len(sessions)
    if not 1 <= idx <= len(sessions):
        print(f"session must be 1..{len(sessions)}")
        return 2
    spec = actions_to_spec(sessions[idx - 1], cfg.machine_id, note=args.note)
    out = Path(args.out)
    out.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[export] session {idx}: {len(spec['actions'])} step(s), "
          f"{len(spec['skipped'])} skipped -> {out}")
    if spec["needs_review"]:
        print("  REVIEW REQUIRED: replace every {{FIELD:...}} with literal text "
              "or a vault 'credential' name, then run:")
    print(f"    workforce-runner design {out} --registry registry/")
    return 0


def cmd_app(args) -> int:
    """Employee desktop app (consent window + tray). Needs tkinter + pystray."""
    try:
        from .desktop_gui import run_app
    except ImportError as exc:
        print(f"[error] desktop app needs: pip install -e \".[tray]\" ({exc})")
        return 1
    cfg = Path(args.config) if args.config else None
    return run_app(default_base_dir(), cfg, simulate=args.simulate)


def cmd_routines(args) -> int:
    """Find repeated work in the recorded actions; optionally export one."""
    import json

    from .config import load_config
    from .recorder import ActionLog, actions_to_spec
    from .routines import discover, format_report

    log = ActionLog(default_action_dir())
    files = [Path(f) for f in args.files] if args.files else None
    actions = log.read(files)
    if not actions:
        print("No recorded actions yet (workforce-agent record / app).")
        return 1
    found = discover(actions, min_len=args.min_len,
                     min_occurrences=args.min_occurrences, top=args.top)
    if args.export:
        match = [r for r in found if r["rank"] == args.export]
        if not match:
            print(f"routine #{args.export} not found")
            return 2
        cfg = load_config(args.config)
        spec = actions_to_spec(match[0]["example"], cfg.machine_id,
                               note=f"routine #{args.export}: "
                                    f"{match[0]['occurrences']} runs, "
                                    f"~{match[0]['hours_per_month']} h/month")
        spec["routine"] = {k: match[0][k] for k in
                           ("occurrences", "median_sec", "per_week",
                            "hours_per_month", "coverage", "replayable")}
        Path(args.out).write_text(json.dumps(spec, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print(f"[routines] exported #{args.export} -> {args.out} "
              f"({len(spec['actions'])} steps, {len(spec['skipped'])} skipped)")
        return 0
    if args.json:
        print(json.dumps([{k: v for k, v in r.items() if k != "example"}
                          for r in found], ensure_ascii=False, indent=2))
    else:
        print(format_report(found))
    return 0


def cmd_consent(args) -> int:
    from .consent import ConsentManager

    cm = ConsentManager(default_base_dir())
    if args.revoke:
        cm.revoke()
        print("Consent revoked. The agent will refuse to run.")
        return 0
    if args.grant:
        record = cm.grant(actions=args.with_actions)
        print(f"Consent granted at {record['accepted_at']}")
        print(f"  scope:      {record['scope']}")
        if record.get("actions"):
            print(f"  actions:    {record['actions_scope']}")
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


def _utf8_console() -> None:
    """Windows consoles default to a legacy code page (cp1252/cp874) that
    cannot print Thai or symbols — force UTF-8 and never crash on output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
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
    p_consent.add_argument("--with-actions", action="store_true",
                           help="also consent to UI action recording (record)")
    p_consent.set_defaults(func=cmd_consent)

    p_app = sub.add_parser("app", help="employee desktop app (consent + tray)")
    p_app.add_argument("--config", default="",
                       help="config path (default: <agent home>/config.yaml)")
    p_app.add_argument("--simulate", action="store_true")
    p_app.set_defaults(func=cmd_app)

    p_rec = sub.add_parser("record", help="auto-record UI actions in allowed apps")
    p_rec.add_argument("--config", default="config.yaml")
    p_rec.add_argument("--simulate", action="store_true",
                       help="replay a scripted demo flow (any OS)")
    p_rec.add_argument("--sim-interval", type=float, default=0.2,
                       help=argparse.SUPPRESS)
    p_rec.add_argument("--duration-sec", type=float, default=0)
    p_rec.set_defaults(func=cmd_record)

    p_pause = sub.add_parser("pause", help="pause action recording")
    p_pause.add_argument("--minutes", type=float, default=0,
                         help="auto-resume after N minutes (0 = until resume)")
    p_pause.set_defaults(func=cmd_pause)

    p_resume = sub.add_parser("resume", help="resume action recording")
    p_resume.set_defaults(func=cmd_resume)

    p_exp = sub.add_parser("export-spec",
                           help="convert a recorded session to a runner design spec")
    p_exp.add_argument("files", nargs="*", help="action files (default: local dir)")
    p_exp.add_argument("--config", default="config.yaml")
    p_exp.add_argument("--list", action="store_true", help="list sessions")
    p_exp.add_argument("--session", type=int, default=0,
                       help="session number from --list (default: latest)")
    p_exp.add_argument("--gap-min", type=float, default=15)
    p_exp.add_argument("--note", default="")
    p_exp.add_argument("--out", default="recorded_spec.json")
    p_exp.set_defaults(func=cmd_export_spec)

    p_rt = sub.add_parser("routines", help="find repeated work in recorded actions")
    p_rt.add_argument("files", nargs="*", help="action files (default: local dir)")
    p_rt.add_argument("--config", default="config.yaml")
    p_rt.add_argument("--min-len", type=int, default=3)
    p_rt.add_argument("--min-occurrences", type=int, default=3)
    p_rt.add_argument("--top", type=int, default=10)
    p_rt.add_argument("--json", action="store_true")
    p_rt.add_argument("--export", type=int, default=0,
                      help="write routine #N as a runner design spec")
    p_rt.add_argument("--out", default="routine_spec.json")
    p_rt.set_defaults(func=cmd_routines)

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