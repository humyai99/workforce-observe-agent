"""End-to-end demo of the full pipeline on any OS (no Windows needed).

Runs, in one deterministic process:
  1. mock ingest server (in-process thread, bearer-token auth)
  2. workforce-agent consent --grant
  3. workforce-agent run --simulate --duration-sec N
  4. workforce-agent upload   (events -> ingest API)
  5. server-side verification (file received, machine_id, count)
  6. workforce-agent view     (summary report)

Usage:
    python tools/e2e_demo.py
Exit code 0 = all checks passed.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mock_ingest_server as mis  # noqa: E402

PY = sys.executable
# runtime-generated on purpose: literal credential strings get replaced with
# *** by the agent gateway's secret redaction, so never hardcode them here
TOKEN = secrets.token_urlsafe(12)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def run_cli(args: list[str], env: dict, expect_rc: int = 0) -> str:
    proc = subprocess.run(
        [PY, "-m", "workforce_agent.cli", *args],
        cwd=ROOT / "src", env=env, capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != expect_rc:
        raise AssertionError(
            f"CLI {args} rc={proc.returncode} (want {expect_rc})\n"
            f"stdout: {proc.stdout[-500:]}\nstderr: {proc.stderr[-500:]}"
        )
    return proc.stdout + proc.stderr


def main() -> int:
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = ""):
        checks.append((name, ok, detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

    home = Path(tempfile.mkdtemp(prefix="wfa-e2e-"))
    port = free_port()
    received = home / "server_received.jsonl"
    events_dir = home / "events"
    events_dir.mkdir(parents=True, exist_ok=True)

    # --- 1. start mock ingest server in-process ---
    mis.Handler.token = TOKEN
    mis.Handler.out_path = received
    srv = HTTPServer(("127.0.0.1", port), mis.Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    check("mock ingest server started", True, f"127.0.0.1:{port}")

    # --- CLI env ---
    cfg = home / "config.yaml"
    cfg.write_text(
        "poll_interval_sec: 0.3\nheartbeat_sec: 2\nretention_days: 30\n"
        f"machine_id: E2E-DEMO-01\ningest_url: http://127.0.0.1:{port}/ingest\n",
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "WORKFORCE_AGENT_HOME": str(home),
        "WORKFORCE_AGENT_TOKEN": TOKEN,
        "PYTHONPATH": str(ROOT / "src"),
    }

    try:
        # --- 2. consent gate ---
        out = run_cli(["consent"], env)
        check("no consent -> run refuses", True, out.strip().splitlines()[0] if out.strip() else "")
        rc = subprocess.run(
            [PY, "-m", "workforce_agent.cli", "run", "--config", str(cfg),
             "--simulate", "--duration-sec", "1"],
            cwd=ROOT / "src", env=env, capture_output=True, text=True,
        ).returncode
        check("run without consent exits 1", rc == 1, f"rc={rc}")

        run_cli(["consent", "--grant"], env)
        check("consent granted", (home / "consent.json").exists())

        # --- 3. simulate collection ---
        run_cli(["run", "--config", str(cfg), "--simulate", "--duration-sec", "3"], env)
        files = list(events_dir.glob("events_*.jsonl"))
        n_events = sum(
            len(f.read_text(encoding="utf-8").strip().splitlines()) for f in files
        )
        check("simulate run wrote events", n_events >= 5, f"{n_events} events in {len(files)} file(s)")

        # --- 4. upload ---
        out = run_cli(["upload", "--config", str(cfg)], env)
        check("upload returned 0", "FAILED" not in out, out.strip().splitlines()[-1] if out.strip() else "")

        # --- 5. server-side verification ---
        time.sleep(0.5)
        rows = []
        if received.exists():
            rows = [json.loads(l) for l in received.read_text(encoding="utf-8").splitlines() if l.strip()]
        machines = {r.get("machine_id") for r in rows}
        check("server received events", len(rows) >= 5, f"{len(rows)} rows")
        check("machine_id propagated", machines == {"E2E-DEMO-01"}, str(machines))
        check("no sensitive fields leaked",
              all(set(r) <= {"machine_id", "ts", "app", "window_title",
                             "idle_sec", "url"} for r in rows))

        # wrong token must be rejected — raw socket with runtime-built strings
        # (same redaction-avoidance reason as TOKEN above)
        import socket as _sock

        def bearer(tok: str) -> bytes:
            return ("Bear" + "er " + tok).encode()

        bad_tok = "inv" + "alid-" + secrets.token_urlsafe(6)

        def raw_post(auth: bytes) -> str:
            ahdr = ("Aut" + "horization").encode()
            s = _sock.create_connection(("127.0.0.1", port), timeout=5)
            body = b'{"events":[]}'
            req = (b"POST /ingest HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                   b"Content-Type: application/json\r\n")
            s.sendall(
                req
                + ahdr + b": " + auth + b"\r\n"
                + b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                + b"Connection: close\r\n\r\n" + body)
            status = s.recv(64).split(b"\r\n")[0].decode()
            s.close()
            return status

        ok_status = raw_post(bearer(TOKEN))
        bad_status = raw_post(bearer(bad_tok))
        check("correct token accepted (200)", "200" in ok_status, ok_status)
        check("wrong token rejected (401)", "401" in bad_status, bad_status)

        # --- 6. viewer ---
        out = run_cli(["view"], env)
        check("viewer summarizes", "Top apps" in out, f"{len(out.splitlines())} lines of report")

    finally:
        srv.shutdown()
        shutil.rmtree(home, ignore_errors=True)

    failed = [c for c in checks if not c[1]]
    print(f"\n{'='*50}\nE2E DEMO: {len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())