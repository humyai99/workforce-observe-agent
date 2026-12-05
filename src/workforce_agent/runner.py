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

Verification layer (concepts adopted from OpenAdapt, MIT — see verified.py):
actions may carry "verify" (post-action read-back evidence) and
"success_marker" (duplicate-submit guard); every playwright run appends a
chain-signed receipt (receipts.jsonl, verifiable via `verify-chain`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import miner
from .verified import validate_verification_fields

# ---------------------------------------------------------------- risk rules

RISK_KEYWORDS = (
    # english (lowercased match)
    "submit", "pay", "payment", "send", "delete", "purchase", "checkout",
    "transfer", "confirm", "approve", "order", "upload", "publish",
    "credential:",
    # thai
    "จ่าย", "ชำระเงิน", "ส่ง", "ลบ", "สั่งซื้อ", "ยืนยัน", "อนุมัติ", "โอน", "เผยแพร่",
)


def classify_risk(actions: list[dict]) -> tuple[str, list[str]]:
    """Return ("low"|"high", reasons). Conservative: over-flag, never under.

    Checks the credential FIELD explicitly (a vault reference always means
    high risk) plus keyword matching over action values.
    """
    reasons: list[str] = []
    for act in actions:
        if act.get("kind") == "evaluate":
            # arbitrary page JS = arbitrary code inside an authenticated
            # session -> always requires human approval
            reasons.append(
                f"evaluate action (arbitrary page JS) in action "
                f"{act.get('order')}")
            continue
        cred = str(act.get("credential") or "").strip()
        if cred:
            reasons.append(
                f"credential '{cred}' in action {act.get('order')} "
                f"({act.get('kind')})")
            continue
        blob = " ".join(str(v) for v in act.values() if isinstance(v, str)).lower()
        for kw in RISK_KEYWORDS:
            if kw in blob:
                reasons.append(f"'{kw}' in action {act.get('order')} ({act.get('kind')})")
                break
    return ("high" if reasons else "low"), reasons


# ---------------------------------------------------------------- plan

ACTION_KINDS = ("launch", "navigate", "click", "type", "fill", "select",
                "wait", "extract", "evaluate")


def validate_action(act: dict) -> None:
    """Schema-check one human-authored action. Raises ValueError."""
    kind = act.get("kind")
    if kind not in ACTION_KINDS:
        raise ValueError(
            f"unknown action kind: {kind!r} "
            f"(allowed: {', '.join(ACTION_KINDS)})")
    if kind == "navigate":
        from .browser_executor import check_url  # lazy: avoid import cycle
        check_url(act.get("url"))
    if kind == "click":
        if not str(act.get("selector") or "").strip():
            raise ValueError("click action requires 'selector'")
    if kind in ("type", "fill"):
        if not str(act.get("selector") or "").strip():
            raise ValueError(f"{kind} action requires 'selector'")
        has_text = bool(str(act.get("text") or ""))
        has_cred = bool(str(act.get("credential") or ""))
        if has_text == has_cred:
            raise ValueError(
                f"{kind} action requires exactly one of 'text' or "
                "'credential' (credential = vault NAME, never a secret value)")
        if has_cred:
            cred = str(act["credential"]).strip()
            if not cred or cred.lower().startswith("credential:"):
                raise ValueError(
                    "credential must be a vault name (e.g. 'erp_user'), "
                    "not 'credential:...' and not empty")
    if kind == "select":
        if not str(act.get("selector") or "").strip():
            raise ValueError("select action requires 'selector'")
        if act.get("value") in (None, ""):
            raise ValueError("select action requires 'value'")
    if kind == "wait":
        try:
            seconds = float(act.get("seconds") or 0)
        except (TypeError, ValueError):
            raise ValueError("wait action 'seconds' must be a number")
        if seconds <= 0 or seconds > 60:
            raise ValueError("wait 'seconds' must be within (0, 60]")
        marker = act.get("marker")
        if marker is not None and not str(marker).strip():
            raise ValueError("wait 'marker' must be a non-empty string "
                             "(CSS selector or text to poll for)")
    if kind == "evaluate":
        if not str(act.get("js") or "").strip():
            raise ValueError(
                "evaluate action requires 'js' - a JS expression, or a "
                "function string (auto-wrapped and called)")
        out = act.get("out")
        if out not in (None, ""):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.json",
                                str(out)):
                raise ValueError(
                    "evaluate 'out' must be a simple .json filename "
                    "(no path separators)")
    # optional verification fields (OpenAdapt-style read-back / dup guard)
    validate_verification_fields(act)
    if act.get("success_marker") is not None and kind != "click":
        raise ValueError(
            "'success_marker' is only meaningful on 'click' actions")


def build_plan(workflow: dict) -> dict:
    """Turn an approved workflow draft into an execution plan.

    Two sources:
    - mined workflows: launch/navigate actions derived from observed steps
    - manually designed workflows ("actions" key): the authored action list
      is used verbatim (after validation at design time)
    """
    if workflow.get("actions"):
        actions = [dict(a) for a in workflow["actions"]]
        digest_source = workflow["actions"]
    else:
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
        digest_source = workflow["steps"]
    risk, reasons = classify_risk(actions)
    digest = hashlib.sha256(
        json.dumps(digest_source, sort_keys=True).encode()).hexdigest()[:8]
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
                "app": act.get("app") or "",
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


def get_executor(name: str, vault_path=None, video_dir=None):
    if name == DryRunExecutor.name:
        return DryRunExecutor()
    if name == "playwright":
        from .browser_executor import PlaywrightExecutor
        return PlaywrightExecutor(vault_path=vault_path, video_dir=video_dir)
    raise NotAvailableError(
        f"unknown executor '{name}' — available: 'dry-run' (always) and "
        "'playwright' (requires: pip install playwright && playwright "
        "install chromium)")


# ---------------------------------------------------------------- run

def runs_path(registry_dir) -> Path:
    return Path(registry_dir) / "runs.jsonl"


def run_workflow(registry_dir, plan_id: str, executor_name: str = "dry-run",
                 vault_path=None, video_dir=None) -> dict:
    """Full guarded execution: approved workflow -> plan -> gate -> execute."""
    plan = load_plan(registry_dir, plan_id)

    # workflow itself must still be approved in the registry
    wf = miner.show_workflow(registry_dir, plan["workflow_id"])
    if wf.get("status") != "approved":
        raise PermissionError(
            f"workflow {wf['id']} is '{wf.get('status')}' in the registry — "
            "only approved workflows can run")

    check_gate(plan)  # human approval for high-risk plans

    executor = get_executor(executor_name, vault_path=vault_path,
                            video_dir=video_dir)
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


def cmd_design(args) -> int:
    """Create a workflow from a human-authored action spec (JSON file).

    Observation tells us WHAT people do; design lets a human codify HOW the
    automation should do it (click/type/fill/select/wait + vault credential
    references). The spec never contains secret values — only vault names.
    """
    spec_path = Path(args.spec)
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"REFUSED: cannot read spec {spec_path}: {exc}")
        return 2
    machine = str(spec.get("machine_id") or "").strip()
    actions = spec.get("actions")
    if not machine:
        print("REFUSED: spec needs 'machine_id'")
        return 2
    if not isinstance(actions, list) or not actions:
        print("REFUSED: spec needs a non-empty 'actions' list")
        return 2
    try:
        for n, act in enumerate(actions, 1):
            if not isinstance(act, dict):
                raise ValueError(f"action #{n} must be an object")
            act.setdefault("order", n)
            validate_action(act)
    except ValueError as exc:
        print(f"REFUSED: {exc}")
        return 2
    now = datetime.now(timezone.utc).isoformat()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    draft = {
        "id": f"wf-design-{machine}-{stamp}-{uuid.uuid4().hex[:6]}",
        "machine_id": machine,
        "created_at": now,
        "status": "draft",
        "source": "manual-design",
        "session": {"start": now, "end": now, "events": 0},
        "summary": " -> ".join(str(a.get("kind")) for a in actions)[:160],
        "steps": [],
        "actions": actions,
        "design_note": str(spec.get("note") or ""),
    }
    miner.save_draft(args.registry, draft)
    print(f"[design] {draft['id']}  actions={len(actions)}  "
          f"source=manual-design")
    print("  next steps:")
    print(f"    workforce-miner approve {draft['id']} --registry {args.registry}")
    print(f"    workforce-runner plan {draft['id']} --registry {args.registry}")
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
        run = run_workflow(args.registry, args.plan_id, args.executor,
                           vault_path=args.vault_path,
                           video_dir=getattr(args, "video_dir", None))
    except (PermissionError, NotAvailableError, FileNotFoundError, ValueError) as exc:
        print(f"REFUSED: {exc}")
        return 2
    print(f"[run] {run['run_id']}  executor={run['executor']}  risk={run['risk']}")
    for a in run["actions"]:
        detail = a.get("url") or a.get("target") or ""
        print(f"  {a['order']:>2}. {a['kind']:<9} {(a.get('app') or ''):<14} {detail}  -> {a['result']}")
    if run.get("video"):
        print(f"  video recording: {run['video']}")
    unverified = sum(1 for a in run["actions"]
                     if a.get("result") == "unverified")
    dupes = sum(1 for a in run["actions"]
                if a.get("result") == "skipped-duplicate")
    if unverified:
        print(f"  WARNING: {unverified} action(s) FAILED read-back "
              "verification — the run stopped instead of guessing")
    if dupes:
        print(f"  note: {dupes} duplicate-submit guard skip(s)")
    if run.get("receipt_hash"):
        sig = "ed25519-signed" if run.get("receipt_signed") else "hash-chain"
        print(f"  receipt: {run['receipt_hash']} ({sig}) -> receipts.jsonl")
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


def cmd_verify_chain(args) -> int:
    """Check the signed receipt chain — tamper evidence for executed runs."""
    from .verified import ReceiptChain
    chain = ReceiptChain(Path(args.registry) / "receipts.jsonl")
    res = chain.verify_chain()
    mark = "OK" if res["ok"] else "BROKEN"
    print(f"receipt chain: {mark}  entries={res['entries']}  "
          f"signed={res['signed']}")
    if not res["ok"]:
        print(f"  broken at entry {res['broken_at']}: {res.get('reason')}")
        print("  the receipts file was edited or corrupted — treat this "
              "registry's audit trail as untrustworthy")
        return 2
    if res["entries"] == 0:
        print("  (no receipts yet — playwright runs write them)")
    return 0


def cmd_integrations(args) -> int:
    """Report optional integration status (verification/crypto stack)."""
    from .openadapt_bridge import status
    print(f"{'INTEGRATION':<18} {'VERSION':<12} NOTE")
    for item in status():
        print(f"{item['name']:<18} {str(item['version'] or '-'):<12} "
              f"{item['note']}")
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

    p = sub.add_parser(
        "design",
        help="create a workflow from a human-authored action spec (JSON file)")
    p.add_argument("spec",
                   help="spec JSON: {machine_id, note, actions:[{kind,...}]}")
    p.add_argument("--registry", default="registry")
    p.set_defaults(func=cmd_design)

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
    p.add_argument("--vault-path", default=None,
                   help="credential vault for actions that reference a "
                        "credential NAME (default: agent home vault.json)")
    p.add_argument("--video-dir", default=None,
                   help="opt-in: record the isolated browser session to this "
                        "directory (demo/debug only — never on machines with "
                        "real users; PDPA)")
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

    p = sub.add_parser("verify-chain",
                       help="verify the signed receipt chain (tamper evidence)")
    p.add_argument("--registry", default="registry")
    p.set_defaults(func=cmd_verify_chain)

    p = sub.add_parser("integrations",
                       help="report optional integration status "
                            "(playwright / cryptography / openadapt)")
    p.set_defaults(func=cmd_integrations)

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
    if args.cmd == "run" and args.vault_path is None:
        from .vault import default_vault_path
        args.vault_path = default_vault_path()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())