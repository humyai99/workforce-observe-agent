"""Windows UI verification harness — run inside an interactive desktop session.

Proves collector + URL capture on a real machine without a human at the
keyboard:

1. find a top-level window whose title contains --target-substring
2. SetFocus() it — same-process focus guarantee (a background process
   cannot reliably keep the foreground otherwise)
3. poll collect_event() and print every result
4. with --agent, run the real agent CLI for --duration seconds afterwards

How to run on Windows (pick one):
- directly in an RDP/console session:
      python tools\\windows_ui_check.py --target-substring mango --polls 6
- headless VM: register a scheduled task with LogonType Interactive and
      Start-ScheduledTask (services/SSH sessions have NO desktop — UIA
      returns nothing there)

Privacy note: use a token-free test URL. A window title containing words
like "token" or "secret" is dropped by PrivacyFilter by design — that is
the filter working, not a bug.
"""
from __future__ import annotations

import argparse
import os
import time


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Windows UI verification harness (interactive desktop session)")
    ap.add_argument("--target-substring", default="mango",
                    help="window title substring to focus (case-insensitive)")
    ap.add_argument("--polls", type=int, default=6,
                    help="number of collect_event() polls (2s apart)")
    ap.add_argument("--agent", action="store_true",
                    help="also run the real agent CLI for --duration seconds")
    ap.add_argument("--duration", type=float, default=14.0)
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--home", default=None,
                    help="WORKFORCE_AGENT_HOME for the --agent run")
    args = ap.parse_args(argv)

    import uiautomation as auto  # type: ignore[import-not-found]  (Windows-only)

    needle = args.target_substring.lower()
    wins = auto.GetRootControl().GetChildren()
    print(f"top-level windows: {len(wins)}", flush=True)
    target = next((w for w in wins if needle in (w.Name or "").lower()), None)
    print(f"target: {target.Name if target else None!r}", flush=True)
    if target is not None:
        target.SetFocus()
        time.sleep(2)
    fg = auto.GetForegroundControl()
    print(f"foreground: {fg.Name if fg else None!r}", flush=True)

    from workforce_agent.collector import collect_event

    got = 0
    for i in range(args.polls):
        ev = collect_event()
        print(f"poll {i}: {ev}", flush=True)
        if ev:
            got += 1
        time.sleep(2)
    print(f"captured {got}/{args.polls} events", flush=True)

    if args.agent:
        if args.home:
            os.environ["WORKFORCE_AGENT_HOME"] = args.home
        from workforce_agent.cli import main as agent_main

        rc = agent_main(["run", "--duration-sec", str(args.duration),
                         "--config", args.config])
        print(f"agent rc: {rc}", flush=True)

    return 0 if got else 1


if __name__ == "__main__":
    raise SystemExit(main())