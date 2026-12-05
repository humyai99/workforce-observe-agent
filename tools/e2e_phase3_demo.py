"""Phase-3 end-to-end demo: mine -> approve -> plan -> risk gate -> execute.

Two simulated machines: one low-risk workflow (runs straight through) and
one high-risk workflow (blocked by the approval gate until a human signs
off). Also exercises the credential vault grant lifecycle and the
sandboxed-executor refusal.

Run:  python tools/e2e_phase3_demo.py     (exit 0 = all checks passed)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
PY = str(REPO / ".venv/bin/python")
sys.path.insert(0, str(SRC))

from workforce_agent import miner, runner, server as srv  # noqa: E402
from workforce_agent.vault import Vault, VaultError  # noqa: E402

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def cli(module: str, args: list[str], env: dict, stdin: str | None = None):
    return subprocess.run([PY, "-m", f"workforce_agent.{module}", *args],
                          env=env, cwd=SRC, capture_output=True, text=True,
                          input=stdin)


def ts(i: int) -> str:
    return (datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
            + timedelta(seconds=30 * i)).isoformat()


def main() -> int:
    work = Path(tempfile.mkdtemp(
        prefix="wfa-phase3-",
        dir="/home/administrator/.hermes/profiles/kun-it/cache/scratch"))
    db = work / "events.db"
    registry = work / "registry"
    vault_path = work / "vault.json"
    env = dict(os.environ, WORKFORCE_AGENT_HOME=str(work / "agent-home"))

    print(f"== phase-3 e2e demo == workdir={work}")

    # 1. seed two machines: low-risk and high-risk sessions
    srv.init_db(db)
    safe_events = [
        {"ts": ts(0), "machine_id": "PC-SAFE", "app": "excel.exe",
         "window_title": "Budget 2027.xlsx - Excel", "idle_sec": 0.0},
        {"ts": ts(1), "machine_id": "PC-SAFE", "app": "outlook.exe",
         "window_title": "Inbox - Siphya Group", "idle_sec": 0.0},
        {"ts": ts(2), "machine_id": "PC-SAFE", "app": "chrome.exe",
         "window_title": "Mango ERP - FIN - Google Chrome", "idle_sec": 0.0,
         "url": "https://mango.spy.co.th/FIN/dashboard"},
    ]
    risky_events = [
        {"ts": ts(0), "machine_id": "PC-RISK", "app": "excel.exe",
         "window_title": "Budget 2027.xlsx - Excel", "idle_sec": 0.0},
        {"ts": ts(1), "machine_id": "PC-RISK", "app": "WINWORD.EXE",
         "window_title": "Submit Approval Form - Word", "idle_sec": 0.0},
        {"ts": ts(2), "machine_id": "PC-RISK", "app": "chrome.exe",
         "window_title": "Mango ERP - FIN - Google Chrome", "idle_sec": 0.0,
         "url": "https://mango.spy.co.th/FIN/submit"},
    ]
    srv.insert_events(db, "PC-SAFE", safe_events)
    srv.insert_events(db, "PC-RISK", risky_events)

    # 2. mine both
    r = cli("miner", ["mine", "--db", str(db), "--registry", str(registry)], env)
    drafts = {json.loads(p.read_text())["machine_id"]: json.loads(p.read_text())
              for p in registry.glob("wf-*.json")}
    check("mined 2 drafts", len(drafts) == 2 and r.returncode == 0,
          f"{sorted(drafts)}")
    if len(drafts) != 2:
        print(r.stdout, r.stderr)
        return 1

    # 3. plan must refuse unapproved workflows
    r = cli("runner", ["plan", drafts["PC-SAFE"]["id"],
                       "--registry", str(registry)], env)
    check("plan refuses unapproved workflow", r.returncode == 2 and "REFUSED" in r.stdout)

    # 4. approve safe workflow in the miner registry, plan it
    miner.set_status(registry, drafts["PC-SAFE"]["id"], "approved",
                     note="e2e phase3", reviewer="kunt-it")
    r = cli("runner", ["plan", drafts["PC-SAFE"]["id"],
                       "--registry", str(registry)], env)
    check("plan low-risk ok", r.returncode == 0 and "risk=low" in r.stdout,
          r.stdout.strip().splitlines()[0] if r.stdout else "")

    # 5. run low-risk straight through (dry-run executor)
    plan_id = runner.list_plans(registry)[0]["plan_id"]
    r = cli("runner", ["run", plan_id, "--registry", str(registry)], env)
    check("low-risk run executed", r.returncode == 0 and "dry-run" in r.stdout)
    runs = runner.read_runs(registry)
    check("run logged to runs.jsonl", len(runs) == 1 and runs[0]["status"] == "completed",
          f"{len(runs)} run(s)")
    kinds = [a["kind"] for a in runs[0]["actions"]]
    check("navigate action derived from url", "navigate" in kinds, str(kinds))

    # 6. high-risk workflow: approve in miner, plan, gate blocks
    miner.set_status(registry, drafts["PC-RISK"]["id"], "approved",
                     note="e2e phase3", reviewer="kunt-it")
    r = cli("runner", ["plan", drafts["PC-RISK"]["id"],
                       "--registry", str(registry)], env)
    check("plan flags high risk", r.returncode == 0 and "risk=high" in r.stdout
          and "HIGH RISK" in r.stdout, r.stdout.strip().splitlines()[0] if r.stdout else "")
    risky_plan = next(p for p in runner.list_plans(registry)
                      if p["risk"] == "high")["plan_id"]

    r = cli("runner", ["run", risky_plan, "--registry", str(registry)], env)
    check("gate blocks unapproved high-risk", r.returncode == 2 and "HIGH RISK" in r.stdout)
    check("nothing executed while blocked", len(runner.read_runs(registry)) == 1)

    # 7. human approval -> run proceeds, audit trail recorded
    r = cli("runner", ["approve", risky_plan, "--registry", str(registry),
                       "--by", "kunt-it", "--note", "checked the form manually"], env)
    check("human approve recorded", r.returncode == 0 and "kunt-it" in r.stdout)
    r = cli("runner", ["run", risky_plan, "--registry", str(registry)], env)
    check("high-risk run after approval", r.returncode == 0)
    runs = runner.read_runs(registry)
    check("audit trail: approved_by on run",
          len(runs) == 2 and runs[-1]["approved_by"] == "kunt-it",
          f"approved_by={runs[-1].get('approved_by') if runs else '?'}")

    # 8. history + feedback
    r = cli("runner", ["history", "--registry", str(registry)], env)
    check("history lists 2 runs", r.returncode == 0 and r.stdout.count("run-") >= 2)
    fb = runner.feedback(registry)
    check("feedback covers both workflows",
          len(fb) == 2 and all(s["completed"] == 1 for s in fb.values()),
          json.dumps({k: v["runs"] for k, v in fb.items()}))

    # 9. credential vault: store via stdin (never argv), issue grants, expiry
    demo_secret = os.urandom(16).hex()
    r = cli("runner", ["vault", "store", "erp_demo",
                       "--vault-path", str(vault_path)], env, stdin=demo_secret + "\n")
    check("vault store hides value", r.returncode == 0 and demo_secret not in r.stdout,
          r.stdout.strip())
    r = cli("runner", ["vault", "list", "--vault-path", str(vault_path)], env)
    check("vault list shows name only", "erp_demo" in r.stdout and demo_secret not in r.stdout)

    v = Vault(vault_path)
    grant = v.issue("erp_demo", task_id="task-e2e", ttl_sec=300)
    check("vault grant issued", grant.startswith("cr-") and v.resolve(grant) == demo_secret)
    expired = v.issue("erp_demo", task_id="task-e2e", ttl_sec=0)
    try:
        v.resolve(expired)
        check("expired grant refused", False, "resolve succeeded!")
    except VaultError:
        check("expired grant refused", True)
    check("vault file is 0600",
          os.name == "nt" or (vault_path.stat().st_mode & 0o777) == 0o600)

    # 10. real executor is not shipped (sandboxed VM requirement)
    r = cli("runner", ["run", plan_id, "--registry", str(registry),
                       "--executor", "browser-use"], env)
    check("browser-use executor refused", r.returncode == 2 and "sandboxed VM" in r.stdout)

    passed = sum(1 for _, ok, _ in CHECKS if ok)
    print(f"\n== {passed}/{len(CHECKS)} checks passed ==")
    for name, ok, detail in CHECKS:
        if not ok:
            print(f"  FAILED: {name} — {detail}")
    return 0 if passed == len(CHECKS) else 1


if __name__ == "__main__":
    sys.exit(main())