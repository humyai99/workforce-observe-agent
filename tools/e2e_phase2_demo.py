"""Phase-2 end-to-end demo: agent -> ingest server -> miner -> review.

Starts a real workforce-server on an ephemeral port, runs the workforce-agent
in simulate mode against it, uploads events, then mines workflow drafts and
approves one — the full observe -> store -> learn -> review pipeline on Linux.

Run:  python tools/e2e_phase2_demo.py
Exit code 0 = all checks passed.
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC))

from workforce_agent import server as srv  # noqa: E402

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http_json(url: str, token: str | None = None, payload: dict | None = None,
              method: str = "GET", timeout: float = 10):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read())


def main() -> int:
    token = secrets.token_urlsafe(16)
    os.environ["WORKFORCE_SERVER_TOKEN"] = token
    os.environ["WORKFORCE_AGENT_TOKEN"] = token  # upload client reads this
    workdir = Path(tempfile.mkdtemp(prefix="wfa-phase2-"))
    db = workdir / "events.db"
    registry = workdir / "registry"
    port = free_port()
    base = f"http://127.0.0.1:{port}"

    print(f"== phase-2 e2e demo == workdir={workdir}")

    # 1. start server
    srv.init_db(db)
    srv.IngestHandler.token = token
    srv.IngestHandler.db_path = str(db)
    httpd = srv.ThreadingHTTPServer(("127.0.0.1", port), srv.IngestHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    check("server started", True, f"{base} db={db.name}")

    # 2. health endpoint open without token
    status, body = http_json(base + "/health")
    check("health ok", status == 200 and body.get("status") == "ok", str(body))

    # 3. agent: consent + simulate collection against this server
    agent_home = workdir / "agent-home"
    env = dict(os.environ, WORKFORCE_AGENT_HOME=str(agent_home))
    py = sys.executable
    cli = [py, "-m", "workforce_agent.cli"]

    r = subprocess.run(cli + ["consent", "--grant"], env=env, cwd=SRC,
                       capture_output=True, text=True)
    check("agent consent granted", r.returncode == 0, r.stdout.strip() or r.stderr.strip())

    # run agent pointed at our ingest URL, 6 seconds of simulated activity
    cfg_path = workdir / "config.yaml"
    cfg_path.write_text(
        "machine_id: E2E-P2-PC01\n"
        "poll_interval_sec: 0.5\n"
        "heartbeat_sec: 5\n"
        "retention_days: 30\n"
        f"ingest_url: {base}/ingest\n",
        encoding="utf-8")

    # agent writes events locally; we then upload via its upload command
    r = subprocess.run(cli + ["run", "--config", str(cfg_path),
                              "--simulate", "--duration-sec", "6"],
                       env=env, cwd=SRC, capture_output=True, text=True)
    check("agent simulated run", r.returncode == 0,
          r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "")

    events_dir = agent_home / "events"
    files = sorted(events_dir.glob("events_*.jsonl*")) if events_dir.exists() else []
    check("agent wrote event files", len(files) >= 1, f"{len(files)} file(s)")

    # 4. upload every file through the agent upload command
    r = subprocess.run(cli + ["upload", "--config", str(cfg_path)],
                       env=env, cwd=SRC, capture_output=True, text=True)
    check("agent upload to server", r.returncode == 0, r.stdout.strip() or r.stderr.strip())

    # 5. stats reflect uploaded events
    status, stats = http_json(base + "/stats", token)
    total = stats.get("total_events", 0)
    check("server received events", total > 0, f"total_events={total}")
    check("machine registered", "E2E-P2-PC01" in stats.get("by_machine", {}),
          json.dumps(stats.get("by_machine", {}), ensure_ascii=False))

    # 5b. phase 1.5: browser URLs stored sanitized (mock emits a token query)
    import sqlite3
    conn = sqlite3.connect(str(db))
    urls = [r[0] for r in conn.execute(
        "SELECT url FROM events WHERE url != '' ORDER BY id")]
    conn.close()
    check("browser urls captured", len(urls) >= 1, f"{len(urls)} url(s)")
    bad = [u for u in urls
           if "?" in u or "#" in u or "@" in u.split("://", 1)[-1]]
    check("urls sanitized (no query/fragment/userinfo)", not bad, str(bad[:2]))

    # 6. wrong token rejected on stats
    try:
        http_json(base + "/stats", "definitely-wrong")
        check("wrong token rejected", False, "unexpected 200")
    except urllib.error.HTTPError as e:
        check("wrong token rejected", e.code == 401, f"HTTP {e.code}")

    # 7. mine drafts from the store
    r = subprocess.run([py, "-m", "workforce_agent.miner", "mine",
                        "--db", str(db), "--registry", str(registry)],
                       env=env, cwd=SRC, capture_output=True, text=True)
    check("miner ran", r.returncode == 0, r.stdout.strip() or r.stderr.strip())

    drafts = sorted(registry.glob("wf-*.json")) if registry.exists() else []
    check("drafts produced", len(drafts) >= 1, f"{len(drafts)} draft(s)")

    # 8. human review flow: list -> show -> approve
    r = subprocess.run([py, "-m", "workforce_agent.miner", "list",
                        "--registry", str(registry)],
                       env=env, cwd=SRC, capture_output=True, text=True)
    check("miner list works", r.returncode == 0 and "draft" in r.stdout,
          r.stdout.strip().splitlines()[1] if len(r.stdout.strip().splitlines()) > 1 else "")

    if drafts:
        wf_id = json.loads(drafts[0].read_text())["id"]
        r = subprocess.run([py, "-m", "workforce_agent.miner", "approve", wf_id,
                            "--registry", str(registry),
                            "--note", "e2e demo approval", "--reviewer", "reviewer-01"],
                           env=env, cwd=SRC, capture_output=True, text=True)
        check("approve workflow", r.returncode == 0 and "approved" in r.stdout,
              r.stdout.strip())

        r = subprocess.run([py, "-m", "workforce_agent.miner", "show", wf_id,
                            "--registry", str(registry)],
                           env=env, cwd=SRC, capture_output=True, text=True)
        approved = r.returncode == 0 and '"status": "approved"' in r.stdout
        check("show reflects approval", approved, wf_id)

        md = drafts[0].with_suffix(".md").read_text(encoding="utf-8")
        check("markdown report exists", "## Steps" in md and "e2e demo approval" in md,
              f"{drafts[0].name}")

    # shutdown + summary
    httpd.shutdown()
    httpd.server_close()

    passed = sum(1 for _, ok, _ in CHECKS if ok)
    print(f"\n== {passed}/{len(CHECKS)} checks passed ==")
    for name, ok, detail in CHECKS:
        if not ok:
            print(f"  FAILED: {name} — {detail}")
    return 0 if passed == len(CHECKS) else 1


if __name__ == "__main__":
    sys.exit(main())