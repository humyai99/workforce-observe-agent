"""Phase 3 tests: runner plan/gate/execute + vault grants + miner urls.

Every safety rule is tested through the CLI dispatch (main(argv)), not just
library functions — per the project pitfall log.
"""
from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, timezone

import pytest

from workforce_agent import miner, runner
from workforce_agent import server as srv
from workforce_agent.vault import Vault, VaultError


# ---------------------------------------------------------------- helpers

def _ts(i: int, base: str = "2026-12-05T08:00:00+00:00") -> str:
    return (datetime.fromisoformat(base) + timedelta(seconds=30 * i)).isoformat()


def _seed(tmp_path, spec: list[tuple[str, str, str | None]]):
    """spec: (app, title, url|None) cycled into events -> one mined draft."""
    db = tmp_path / "p3.db"
    srv.init_db(db)
    events = []
    for i, (app, title, url) in enumerate(spec):
        ev = {"ts": _ts(i), "machine_id": "PC-P3", "app": app,
              "window_title": title, "idle_sec": 0.0}
        if url:
            ev["url"] = url
        events.append(ev)
    srv.insert_events(db, "PC-P3", events)
    registry = tmp_path / "registry"
    assert miner.main(["mine", "--db", str(db), "--registry", str(registry)]) == 0
    items = miner.list_workflows(registry)
    assert len(items) == 1
    return db, registry, items[0]["id"]


SAFE_SPEC = [
    ("excel.exe", "Budget 2027.xlsx - Excel", None),
    ("outlook.exe", "Inbox - Siphya Group", None),
    ("chrome.exe", "Mango ERP - FIN - Google Chrome", "https://mango.spy.co.th/FIN"),
]
RISKY_SPEC = [
    ("excel.exe", "Budget 2027.xlsx - Excel", None),
    ("WINWORD.EXE", "Submit Approval Form - Word", None),
    ("chrome.exe", "Mango ERP - FIN - Google Chrome", "https://mango.spy.co.th/FIN"),
]


# ---------------------------------------------------------------- risk rules

def test_classify_risk_low():
    risk, reasons = runner.classify_risk([
        {"order": 1, "kind": "launch", "app": "excel.exe", "target": "Budget"},
        {"order": 2, "kind": "navigate", "app": "chrome.exe", "url": "https://m.corp/FIN"},
    ])
    assert risk == "low" and reasons == []


@pytest.mark.parametrize("blob", [
    "Submit Approval Form - Word",
    "Payment Run - Excel",
    "ส่งรายงาน - Outlook",
    "ยืนยันการสั่งซื้อ",
    "Delete old files",
])
def test_classify_risk_high(blob):
    risk, reasons = runner.classify_risk([
        {"order": 1, "kind": "launch", "app": "x.exe", "target": blob}])
    assert risk == "high" and reasons


# ---------------------------------------------------------------- plan

def test_build_plan_actions_with_urls(tmp_path):
    _, registry, wf_id = _seed(tmp_path, SAFE_SPEC)
    wf = miner.show_workflow(registry, wf_id)
    plan = runner.build_plan(wf)
    kinds = [a["kind"] for a in plan["actions"]]
    assert "navigate" in kinds  # url step became a navigate action
    nav = next(a for a in plan["actions"] if a["kind"] == "navigate")
    assert nav["url"] == "https://mango.spy.co.th/FIN"
    assert plan["risk"] == "low"
    assert plan["plan_id"].startswith(f"plan-{wf_id}-")


def test_plan_cli_refuses_unapproved(tmp_path, capsys):
    _, registry, wf_id = _seed(tmp_path, SAFE_SPEC)
    rc = runner.main(["plan", wf_id, "--registry", str(registry)])
    assert rc == 2
    assert "REFUSED" in capsys.readouterr().out
    assert runner.list_plans(registry) == []


def test_plan_cli_approved_creates_plan(tmp_path):
    _, registry, wf_id = _seed(tmp_path, RISKY_SPEC)
    miner.set_status(registry, wf_id, "approved")
    assert runner.main(["plan", wf_id, "--registry", str(registry)]) == 0
    plans = runner.list_plans(registry)
    assert len(plans) == 1
    assert plans[0]["risk"] == "high" and plans[0]["status"] == "planned"


# ---------------------------------------------------------------- gate + execute

def test_run_high_risk_without_approval_refused(tmp_path, capsys):
    _, registry, wf_id = _seed(tmp_path, RISKY_SPEC)
    miner.set_status(registry, wf_id, "approved")
    runner.main(["plan", wf_id, "--registry", str(registry)])
    plan_id = runner.list_plans(registry)[0]["plan_id"]

    rc = runner.main(["run", plan_id, "--registry", str(registry)])
    assert rc == 2
    assert "HIGH RISK" in capsys.readouterr().out
    assert not runner.runs_path(registry).exists()  # nothing executed


def test_run_low_risk_executes_without_approval(tmp_path):
    _, registry, wf_id = _seed(tmp_path, SAFE_SPEC)
    miner.set_status(registry, wf_id, "approved")
    runner.main(["plan", wf_id, "--registry", str(registry)])
    plan_id = runner.list_plans(registry)[0]["plan_id"]

    assert runner.main(["run", plan_id, "--registry", str(registry)]) == 0
    runs = runner.read_runs(registry)
    assert len(runs) == 1
    assert runs[0]["status"] == "completed" and runs[0]["executor"] == "dry-run"
    assert runs[0]["approved_by"] is None  # low risk needs no human
    plan = runner.load_plan(registry, plan_id)
    assert plan["status"] == "executed"


def test_approve_then_run_records_audit(tmp_path):
    _, registry, wf_id = _seed(tmp_path, RISKY_SPEC)
    miner.set_status(registry, wf_id, "approved")
    runner.main(["plan", wf_id, "--registry", str(registry)])
    plan_id = runner.list_plans(registry)[0]["plan_id"]

    runner.main(["approve", plan_id, "--registry", str(registry),
                 "--by", "kunt-it", "--note", "verified manually"])
    assert runner.main(["run", plan_id, "--registry", str(registry)]) == 0
    run = runner.read_runs(registry)[-1]
    assert run["approved_by"] == "kunt-it"
    plan = runner.load_plan(registry, plan_id)
    assert plan["approval"]["by"] == "kunt-it"
    assert plan["approval"]["note"] == "verified manually"


def test_rejected_plan_cannot_run(tmp_path):
    _, registry, wf_id = _seed(tmp_path, RISKY_SPEC)
    miner.set_status(registry, wf_id, "approved")
    runner.main(["plan", wf_id, "--registry", str(registry)])
    plan_id = runner.list_plans(registry)[0]["plan_id"]
    runner.main(["reject", plan_id, "--registry", str(registry), "--by", "legal"])

    assert runner.main(["run", plan_id, "--registry", str(registry)]) == 2
    assert not runner.read_runs(registry)


def test_approval_requires_recorder():
    with pytest.raises(ValueError):
        runner.set_approval("reg", "plan-x", "approved", by="  ")


def test_run_refused_if_workflow_no_longer_approved(tmp_path):
    # double enforcement: plan approved, but workflow regressed to draft
    _, registry, wf_id = _seed(tmp_path, SAFE_SPEC)
    miner.set_status(registry, wf_id, "approved")
    runner.main(["plan", wf_id, "--registry", str(registry)])
    plan_id = runner.list_plans(registry)[0]["plan_id"]
    miner.set_status(registry, wf_id, "draft")

    assert runner.main(["run", plan_id, "--registry", str(registry)]) == 2


def test_real_executor_not_available(tmp_path, capsys):
    _, registry, wf_id = _seed(tmp_path, SAFE_SPEC)
    miner.set_status(registry, wf_id, "approved")
    runner.main(["plan", wf_id, "--registry", str(registry)])
    plan_id = runner.list_plans(registry)[0]["plan_id"]

    rc = runner.main(["run", plan_id, "--registry", str(registry),
                      "--executor", "browser-use"])
    assert rc == 2
    assert "unknown executor" in capsys.readouterr().out


def test_history_and_feedback(tmp_path):
    _, registry, wf_id = _seed(tmp_path, SAFE_SPEC)
    miner.set_status(registry, wf_id, "approved")
    runner.main(["plan", wf_id, "--registry", str(registry)])
    plan_id = runner.list_plans(registry)[0]["plan_id"]
    runner.main(["run", plan_id, "--registry", str(registry)])
    runner.main(["run", plan_id, "--registry", str(registry)])

    assert len(runner.read_runs(registry)) == 2
    fb = runner.feedback(registry)
    assert fb[wf_id]["runs"] == 2 and fb[wf_id]["completed"] == 2
    assert fb[wf_id]["actions"] == sum(
        len(r["actions"]) for r in runner.read_runs(registry))


# ---------------------------------------------------------------- vault

def test_vault_store_issue_resolve(tmp_path):
    vpath = tmp_path / "vault.json"
    v = Vault(vpath)
    v.store("erp_pass", "sup3r-s3cret")
    assert v.names() == ["erp_pass"]

    grant = v.issue("erp_pass", task_id="task-1", ttl_sec=300)
    assert grant.startswith("cr-")
    assert v.resolve(grant) == "sup3r-s3cret"
    info = v.grant_info(grant)
    assert info["task_id"] == "task-1"


def test_vault_file_permissions(tmp_path):
    if os.name == "nt":
        pytest.skip("chmod 0600 semantics are POSIX")
    vpath = tmp_path / "vault.json"
    v = Vault(vpath)
    v.store("k", "v")
    mode = stat.S_IMODE(vpath.stat().st_mode)
    assert mode == 0o600


def test_vault_grant_expiry(tmp_path):
    v = Vault(tmp_path / "vault.json")
    v.store("k", "v")
    grant = v.issue("k", task_id="t", ttl_sec=0)  # expires immediately
    with pytest.raises(VaultError):
        v.resolve(grant)
    assert v.prune() == 0  # expired grant already removed on resolve


def test_vault_prune_and_errors(tmp_path):
    v = Vault(tmp_path / "vault.json")
    v.store("k", "v")
    with pytest.raises(VaultError):
        v.issue("missing", task_id="t")
    with pytest.raises(VaultError):
        v.issue("k", task_id="")
    g1 = v.issue("k", task_id="t1", ttl_sec=300)
    g2 = v.issue("k", task_id="t2", ttl_sec=-5)  # already expired
    assert v.prune() == 1
    assert v.resolve(g1) == "v"


def test_vault_redact(tmp_path):
    v = Vault(tmp_path / "vault.json")
    v.store("k", "top-s3cret")
    out = v.redact("logging line with top-s3cret inside")
    assert "top-s3cret" not in out and "[redacted]" in out


# ---------------------------------------------------------------- miner urls

def test_mined_steps_carry_urls(tmp_path):
    _, registry, wf_id = _seed(tmp_path, SAFE_SPEC)
    wf = miner.show_workflow(registry, wf_id)
    chrome_step = next(s for s in wf["steps"] if s["app"] == "chrome.exe")
    assert chrome_step["urls"] == ["https://mango.spy.co.th/FIN"]
    excel_step = next(s for s in wf["steps"] if s["app"] == "excel.exe")
    assert excel_step["urls"] == []


# ---------------------------------------------------------------- evaluate action

def test_evaluate_action_validation():
    runner.validate_action({"kind": "evaluate", "js": "async () => 1",
                            "out": "fa.json"})
    for bad in ({"kind": "evaluate"},
                {"kind": "evaluate", "js": "   "},
                {"kind": "evaluate", "js": "1", "out": "../evil.json"},
                {"kind": "evaluate", "js": "1", "out": "a/b.json"},
                {"kind": "evaluate", "js": "1", "out": "fa.txt"}):
        with pytest.raises(ValueError):
            runner.validate_action(bad)


def test_evaluate_is_always_high_risk():
    risk, reasons = runner.classify_risk(
        [{"order": 3, "kind": "evaluate", "js": "1 + 1"}])
    assert risk == "high"
    assert any("evaluate" in r for r in reasons)


def test_wait_marker_validation():
    runner.validate_action({"kind": "wait", "seconds": 5})
    runner.validate_action({"kind": "wait", "seconds": 5,
                            "marker": "#ready"})
    with pytest.raises(ValueError):
        runner.validate_action({"kind": "wait", "seconds": 5,
                                "marker": "   "})