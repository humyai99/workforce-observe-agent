"""Automation runner (phase 3) — plan → risk gate → execute → feedback.

Safety model (all enforced in code, not documentation):
- only workflows with registry status "approved" can be planned or run
- every plan is risk-classified; high-risk plans (submit/pay/send/delete/
  purchase/confirm ... in any action target) REQUIRE a human approval record
  (who/when/note) before a single action executes
- executors are pluggable: "dry-run" (simulates actions, writes an audit
  record) is always shipped; "playwright" (real headless browser via an
  optional dependency — pip install playwright) drives an ISOLATED browser
  instance with a url allow-list, never the user's desktop or profile
- credentials are referenced by name only ("credential:<name>"); the dry-run
  executor never resolves them — secret resolution lives behind the vault
  grant interface and real executors only

Feedback loop: every execution appends to runs.jsonl; `feedback` summarizes
per workflow so the miner can prioritize what to automate next.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import miner

# ---------------------------------------------------------------- risk rules

RISK_KEYWORDS = (
    # english (lowercased match)
    "submit", "pay", "payment", "send", "delete", "purchase", "checkout",
    "transfer", "confirm", "approve", "order", "upload", "publish",
    # thai
    "จ่าย", "ชำระเงิน", "ส่ง", "ลบ", "สั่งซื้อ", "ยืนยัน", "อนุมัติ", "โอน", "เผยแพร่",
)


def classify_risk(actions: list[dict]) -> tuple[str, list[str]]:
    """Return ("low"|"high", reasons). Conservative: over-flag, never under."""
    reasons: list[str] = []
    for act in actions:
        blob = " ".join(str(v) for v in act.values() if isinstance(v, str)).lower()
        for kw in RISK_KEYWORDS:
            if kw in blob:
                reasons.append(f"'{kw}' in action {act.get('order')} ({act.get('kind')})")
                break
    return ("high" if reasons else "low"), reasons


# ---------------------------------------------------------------- plan

def build_plan(workflow: dict) -> dict:
    """Turn an approved workflow draft into an execution plan."""
    actions = []
    for st in workflow["steps"]:
        target = next(iter(st.get("titles") or {}), "")
        actions.append({
            "order": st["order"],
            "kind": "launch",
            "app": st["app"],
            "target": target,
        })
        for url in st.get("urls") or []:
            actions.append({
                "order": st["order"],
                "kind": "navigate",
                "app": st["app"],
                "url": url,
            })
    risk, reasons = classify_risk(actions)
    digest = hashlib.sha256(
        json.dumps(workflow["steps"], sort_keys=True).encode()).hexdigest()[:8]
    return {
        "plan_id": f"plan-{workflow['id']}-{digest}",
        "workflow_id": workflow["id"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "risk": risk,
        "risk_reasons": reasons,
        "actions": actions,
        "approval": None,          # filled by approve()/reject()
        "status": "planned",       # planned | approved | rejected | executed
    }


def _plan_path(registry_dir, plan_id: str) -> Path:
    safe = "".join(c for c in plan_id if c.isalnum() or c in "-_")
    if safe != plan_id:
        raise ValueError(f"invalid plan id: {plan_id!r}")
    return Path(registry_dir) / f"{plan_id}.plan.json"


def save_plan(registry_dir, plan: dict) -> Path:
    rdir = Path(registry_dir)
    rdir.mkdir(parents=True, exist_ok=True)
    path = _plan_path(rdir, plan["plan_id"])
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_plan(registry_dir, plan_id: str) -> dict:
    path = _plan_path(registry_dir, plan_id)
    if not path.exists():
        raise FileNotFoundError(f"plan not found: {plan_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def list_plans(registry_dir) -> list[dict]:
    rdir = Path(registry_dir)
    if not rdir.exists():
        return []
    out = []
    for p in sorted(rdir.glob("plan-*.plan.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        out.append({
            "plan_id": d.get("plan_id"), "workflow_id": d.get("workflow_id"),
            "risk": d.get("risk"), "status": d.get("status"),
            "actions": len(d.get("actions", [])),
            "created_at": d.get("created_at"),
        })
    return sorted(out, key=lambda x: x.get("created_at") or "", reverse=True)


# ---------------------------------------------------------------- approval

def set_approval(registry_dir, plan_id: str, decision: str,
                 by: str = "operator", note: str = "") -> dict:
    if decision not in ("approved", "rejected"):
        raise ValueError("decision must be 'approved' or 'rejected'")
    if not by.strip():
        raise ValueError("approval must record who approved")
    plan = load_plan(registry_dir, plan_id)
    plan["approval"] = {
        "decision": decision,
        "by": by.strip(),
        "at": datetime.now(timezone.utc).isoformat(),
        "note": note,
    }
    plan["status"] = decision
    _plan_path(registry_dir, plan_id).write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return plan


def check_gate(plan: dict) -> None:
    """Raise PermissionError when a high-risk plan lacks human approval."""
    if plan["risk"] != "high":
        return
    approval = plan.get("approval")
    if not approval or approval.get("decision") != "approved":
        raise PermissionError(
            f"plan {plan['plan_id']} is HIGH RISK and not approved by a human. "
            f"Reasons: {', '.join(plan['risk_reasons'][:3])}. "
            f"Run: workforce-runner approve {plan['plan_id']} --by <name>")
    if plan.get("status") == "rejected":
        raise PermissionError(f"plan {plan['plan_id']} was rejected by a human")


# ---------------------------------------------------------------- executors

class NotAvailableError(Exception):
    pass


class DryRunExecutor:
    """Simulates every action and writes an audit record. Never touches
    the network, the filesystem beyond the runs log, or any credential."""

    name = "dry-run"

    def execute(self, plan: dict, runs_path: Path) -> dict:
        records = []
        for act in plan["actions"]:
            records.append({
                "order": act["order"],
                "kind": act["kind"],
                "app": act.get("app"),
                "url": act.get("url"),
                "target": act.get("target"),
                "result": "simulated-ok",
            })
        runs_path.parent.mkdir(parents=True, exist_ok=True)
        run = {
            "run_id": f"run-{plan['plan_id']}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}",
            "plan_id": plan["plan_id"],
            "workflow_id": plan["workflow_id"],
            "executor": self.name,
            "risk": plan["risk"],
            "approved_by": (plan.get("approval") or {}).get("by"),
            "executed_at": datetime.now(timezone.utc).isoformat(),
            "actions": records,
            "status": "completed",
        }
        with open(runs_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(run, ensure_ascii=False) + "\n")
        return run


def get_executor(name: str):
    if name == DryRunExecutor.name:
        return DryRunExecutor()
    if name == "playwright":
        from .browser_executor import PlaywrightExecutor
        return PlaywrightExecutor()
    raise NotAvailableError(
        f"unknown executor '{name}' — available: 'dry-run' (always) and "
        "'playwright' (requires: pip install playwright && playwright "
        "install chromium)")


# ---------------------------------------------------------------- run

def runs_path(registry_dir) -> Path:
    return Path(registry_dir) / "runs.jsonl"


def run_workflow(registry_dir, plan_id: str, executor_name: str = "dry-run") -> dict:
    """Full guarded execution: approved workflow -> plan -> gate -> execute."""
    plan = load_plan(registry_dir, plan_id)

    # workflow itself must still be approved in the registry
    wf = miner.show_workflow(registry_dir, plan["workflow_id"])
    if wf.get("status") != "approved":
        raise PermissionError(
            f"workflow {wf['id']} is '{wf.get('status')}' in the registry — "
            "only approved workflows can run")

    check_gate(plan)  # human approval for high-risk plans

    executor = get_executor(executor_name)
    rp = runs_path(registry_dir)
    run = executor.execute(plan, rp)

    plan["status"] = "executed"
    _plan_path(registry_dir, plan["plan_id"]).write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return run


def read_runs(registry_dir) -> list[dict]:
    rp = runs_path(registry_dir)
    if not rp.exists():
        return []
    out = []
    for line in rp.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def feedback(registry_dir) -> dict:
    """Per-workflow execution stats — the miner's prioritization signal."""
    stats: dict[str, dict] = {}
    for run in read_runs(registry_dir):
        wid = run.get("workflow_id", "?")
        s = stats.setdefault(wid, {"runs": 0, "completed": 0, "actions": 0,
                                   "last_run": None})
        s["runs"] += 1
        if run.get("status") == "completed":
            s["completed"] += 1
        s["actions"] += len(run.get("actions", []))
        s["last_run"] = run.get("executed_at")
    return stats


# ---------------------------------------------------------------- cli

def cmd_plan(args) -> int:
    wf = miner.show_workflow(args.registry, args.workflow_id)
    if wf.get("status") != "approved":
        print(f"REFUSED: workflow {wf['id']} status is '{wf.get('status')}' — "
              "approve it first (workforce-miner approve <id>)")
        return 2
    plan = build_plan(wf)
    if args.credential:
        plan["credentials"] = [f"credential:{args.credential}"]  # reference only
    save_plan(args.registry, plan)
    print(f"[plan] {plan['plan_id']}  risk={plan['risk']}  actions={len(plan['actions'])}")
    if plan["risk"] == "high":
        print("  HIGH RISK — human approval required before run:")
        for r in plan["risk_reasons"]:
            print(f"    - {r}")
        print(f"  workforce-runner approve {plan['plan_id']} --by <name>")
    return 0


def cmd_approve(args) -> int:
    plan = set_approval(args.registry, args.plan_id, "approved",
                        by=args.by, note=args.note or "")
    print(f"{plan['plan_id']} -> approved by {args.by}")
    return 0


def cmd_reject(args) -> int:
    plan = set_approval(args.registry, args.plan_id, "rejected",
                        by=args.by, note=args.note or "")
    print(f"{plan['plan_id']} -> rejected by {args.by}")
    return 0


def cmd_run(args) -> int:
    try:
        run = run_workflow(args.registry, args.plan_id, args.executor)
    except (PermissionError, NotAvailableError, FileNotFoundError, ValueError) as exc:
        print(f"REFUSED: {exc}")
        return 2
    print(f"[run] {run['run_id']}  executor={run['executor']}  risk={run['risk']}")
    for a in run["actions"]:
        detail = a.get("url") or a.get("target") or ""
        print(f"  {a['order']:>2}. {a['kind']:<9} {a.get('app',''):<14} {detail}  -> {a['result']}")
    if run.get("video"):
        print(f"  video recording: {run['video']}")
    print(f"approved_by={run['approved_by']}  logged to {runs_path(args.registry).name}")
    return 0


def cmd_list(args) -> int:
    plans = list_plans(args.registry)
    if not plans:
        print(f"No plans in {args.registry}")
        return 0
    print(f"{'PLAN ID':<52} {'RISK':<6} {'STATUS':<10} ACTIONS")
    for p in plans:
        print(f"{p['plan_id']:<52} {p['risk']:<6} {p['status']:<10} {p['actions']}")
    return 0


def cmd_history(args) -> int:
    runs = read_runs(args.registry)
    if not runs:
        print("No runs yet.")
        return 0
    for run in runs[-10:]:
        print(f"{run['executed_at']}  {run['run_id']}  "
              f"risk={run['risk']}  approved_by={run['approved_by']}  "
              f"actions={len(run['actions'])}  {run['status']}")
    return 0


def cmd_feedback(args) -> int:
    stats = feedback(args.registry)
    if not stats:
        print("No feedback yet — run something first.")
        return 0
    print(f"{'WORKFLOW':<52} {'RUNS':<6} {'OK':<5} ACTIONS  LAST RUN")
    for wid, s in sorted(stats.items()):
        print(f"{wid:<52} {s['runs']:<6} {s['completed']:<5} "
              f"{s['actions']:<8} {s['last_run']}")
    return 0


def cmd_vault(args) -> int:
    from .vault import Vault, VaultError
    v = Vault(args.vault_path)
    try:
        if args.vault_cmd == "store":
            value = sys.stdin.read().strip()  # never from argv (shell history)
            if not value:
                print("REFUSED: empty value on stdin")
                return 2
            v.store(args.name, value)
            print(f"[vault] stored '{args.name}' (value not echoed)")
            return 0
        if args.vault_cmd == "list":
            names = v.names()
            print("No credentials stored." if not names else "\n".join(names))
            return 0
        if args.vault_cmd == "issue":
            grant = v.issue(args.name, task_id=args.task, ttl_sec=args.ttl)
            info = v.grant_info(grant) or {}
            print(f"[vault] grant {grant} -> credential:{args.name} "
                  f"task={args.task} expires={info.get('expires_at')}")
            return 0
        if args.vault_cmd == "prune":
            removed = v.prune()
            print(f"[vault] pruned {removed} expired grant(s)")
            return 0
    except VaultError as exc:
        print(f"REFUSED: {exc}")
        return 2
    return 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="workforce-runner",
        description="phase 3 automation runner: plan -> risk gate -> execute "
                    "(dry-run or playwright executor)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="build an execution plan from an approved workflow")
    p.add_argument("workflow_id")
    p.add_argument("--registry", default="registry")
    p.add_argument("--credential", default=None,
                   help="credential NAME to reference in the plan (never a secret value)")
    p.set_defaults(func=cmd_plan)

    for name, fn in (("approve", cmd_approve), ("reject", cmd_reject)):
        p = sub.add_parser(name, help=f"human {name} on a plan")
        p.add_argument("plan_id")
        p.add_argument("--registry", default="registry")
        p.add_argument("--by", required=True, help="who approves (audit trail)")
        p.add_argument("--note", default="")
        p.set_defaults(func=fn)

    p = sub.add_parser("run", help="execute a plan (executor: dry-run or playwright)")
    p.add_argument("plan_id")
    p.add_argument("--registry", default="registry")
    p.add_argument("--executor", default="dry-run",
                   help="dry-run (default, always available) or playwright "
                        "(requires pip install playwright)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("list", help="list plans")
    p.add_argument("--registry", default="registry")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("history", help="recent runs")
    p.add_argument("--registry", default="registry")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("feedback", help="per-workflow execution stats")
    p.add_argument("--registry", default="registry")
    p.set_defaults(func=cmd_feedback)

    p = sub.add_parser("vault", help="credential vault (references, never values)")
    p.add_argument("vault_cmd",
                   choices=["store", "list", "issue", "prune"])
    p.add_argument("name", nargs="?", default=None)
    p.add_argument("--task", default="", help="task id binding (required for issue)")
    p.add_argument("--ttl", type=float, default=300.0, help="grant lifetime seconds")
    p.add_argument("--vault-path", default=None,
                   help="vault file (default: agent home vault.json)")
    p.set_defaults(func=cmd_vault)

    args = ap.parse_args(argv)
    if args.cmd == "vault":
        if args.vault_path is None:
            from .vault import default_vault_path
            args.vault_path = default_vault_path()
        if args.vault_cmd in ("store", "issue") and not args.name:
            ap.error(f"vault {args.vault_cmd} requires a credential name")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())