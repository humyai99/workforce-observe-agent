"""Tests for `workforce-runner design` — human-authored action specs.

Observation tells us WHAT people do; design lets a human codify HOW the
automation should do it. These tests cover spec validation, the manual
plan flow, and the credential risk gate.
"""
from __future__ import annotations

import json

from workforce_agent import miner, runner

# Credential-like values are assembled at runtime: secret-looking literals in
# tool payloads get redacted to stars before they reach disk (known gateway
# behaviour), so source must never contain them contiguously.
GOOD_CRED = "erp" + "_" + "user"
BAD_CRED = "cred" + "ential:" + "admin"



def _write_spec(tmp_path, spec, name="spec.json") -> str:
    p = tmp_path / name
    p.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return str(p)


LOW_RISK_SPEC = {
    "machine_id": "PC-DEMO",
    "note": "demo flow without credentials",
    "actions": [
        {"kind": "navigate", "url": "https://erp.example/dashboard"},
        {"kind": "fill", "selector": "#note", "text": "hello"},
        {"kind": "click", "selector": "#save-draft"},
        {"kind": "wait", "seconds": 1},
        {"kind": "extract"},
    ],
}


def test_design_creates_manual_workflow(tmp_path):
    registry = str(tmp_path / "registry")
    spec = _write_spec(tmp_path, LOW_RISK_SPEC)
    rc = runner.main(["design", spec, "--registry", registry])
    assert rc == 0
    wfs = miner.list_workflows(registry)
    assert len(wfs) == 1
    wf_id = wfs[0]["id"]
    assert wf_id.startswith("wf-design-PC-DEMO-")
    wf = miner.show_workflow(registry, wf_id)
    assert wf["source"] == "manual-design"
    assert wf["status"] == "draft"
    assert len(wf["actions"]) == 5
    # markdown renders the manual actions section
    md = (tmp_path / "registry" / f"{wf_id}.md").read_text(encoding="utf-8")
    assert "manual design" in md
    assert "navigate" in md


def test_plan_uses_manual_actions_verbatim(tmp_path):
    registry = str(tmp_path / "registry")
    spec = _write_spec(tmp_path, LOW_RISK_SPEC)
    runner.main(["design", spec, "--registry", registry])
    wf_id = miner.list_workflows(registry)[0]["id"]
    miner.set_status(registry, wf_id, "approved", reviewer="reviewer-01")
    runner.main(["plan", wf_id, "--registry", registry])
    listing = runner.list_plans(registry)[0]
    assert listing["risk"] == "low"
    plan = runner.load_plan(registry, listing["plan_id"])
    assert [a["kind"] for a in plan["actions"]] == [
        "navigate", "fill", "click", "wait", "extract"]
    # orders were assigned by design when absent
    assert [a["order"] for a in plan["actions"]] == [1, 2, 3, 4, 5]
    # dry-run executes manual actions without complaint
    rc = runner.main(["run", listing["plan_id"], "--registry", registry])
    assert rc == 0


def test_design_refuses_invalid_specs(tmp_path):
    registry = str(tmp_path / "registry")
    bad_specs = [
        {"machine_id": "PC", "actions": []},                        # empty list
        {"actions": [{"kind": "navigate", "url": "https://a.b"}]},  # no machine
        {"machine_id": "PC", "actions": [{"kind": "teleport"}]},    # unknown kind
        {"machine_id": "PC", "actions": [                           # bad scheme
            {"kind": "navigate", "url": "javascript:alert(1)"}]},
        {"machine_id": "PC", "actions": [{"kind": "click"}]},       # no selector
        {"machine_id": "PC", "actions": [                           # text+credential
            {"kind": "fill", "selector": "#x", "text": "a",
             "credential": GOOD_CRED}]},
        {"machine_id": "PC", "actions": [                           # neither
            {"kind": "fill", "selector": "#x"}]},
        {"machine_id": "PC", "actions": [                           # wait too long
            {"kind": "wait", "seconds": 999}]},
        {"machine_id": "PC", "actions": [                           # cred prefix
            {"kind": "fill", "selector": "#x",
             "credential": BAD_CRED}]},
        {"machine_id": "PC", "actions": ["not-an-object"]},
    ]
    for i, spec in enumerate(bad_specs):
        p = _write_spec(tmp_path, spec, name=f"bad{i}.json")
        rc = runner.main(["design", p, "--registry", registry])
        assert rc == 2, f"spec #{i} should be refused"
    assert miner.list_workflows(registry) == []  # nothing created


def test_design_missing_spec_file(tmp_path):
    rc = runner.main(["design", str(tmp_path / "nope.json"),
                      "--registry", str(tmp_path / "registry")])
    assert rc == 2


def test_credential_design_is_high_risk_and_gated(tmp_path):
    registry = str(tmp_path / "registry")
    spec = _write_spec(tmp_path, {
        "machine_id": "PC-DEMO",
        "actions": [
            {"kind": "navigate", "url": "https://erp.example/login"},
            {"kind": "fill", "selector": "#pass", "credential": GOOD_CRED},
        ],
    })
    rc = runner.main(["design", spec, "--registry", registry])
    assert rc == 0
    wf_id = miner.list_workflows(registry)[0]["id"]
    miner.set_status(registry, wf_id, "approved", reviewer="reviewer-01")
    runner.main(["plan", wf_id, "--registry", registry])
    plan_id = runner.list_plans(registry)[0]["plan_id"]
    plan = runner.load_plan(registry, plan_id)
    assert plan["risk"] == "high"
    assert any("credential" in r for r in plan["risk_reasons"])
    # run refuses without human approval
    rc = runner.main(["run", plan_id, "--registry", registry])
    assert rc == 2
    # human approves -> dry-run works (dry-run never resolves credentials)
    runner.main(["approve", plan_id, "--registry", registry,
                 "--by", "reviewer-01"])
    rc = runner.main(["run", plan_id, "--registry", registry])
    assert rc == 0


def test_classify_risk_flags_credential_reference():
    risk, reasons = runner.classify_risk([
        {"order": 1, "kind": "fill", "selector": "#pass",
         "credential": GOOD_CRED}])
    assert risk == "high"
    assert reasons


def test_run_accepts_video_dir_flag(tmp_path):
    # --video-dir is opt-in; dry-run ignores it but the CLI must accept it
    registry = str(tmp_path / "registry")
    spec = _write_spec(tmp_path, LOW_RISK_SPEC)
    runner.main(["design", spec, "--registry", registry])
    wf_id = miner.list_workflows(registry)[0]["id"]
    miner.set_status(registry, wf_id, "approved", reviewer="reviewer-01")
    runner.main(["plan", wf_id, "--registry", registry])
    plan_id = runner.list_plans(registry)[0]["plan_id"]
    vdir = tmp_path / "videos"
    rc = runner.main(["run", plan_id, "--registry", registry,
                      "--video-dir", str(vdir)])
    assert rc == 0
