"""Tests for the review web UI: API rules + HTTP auth/hardening."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from workforce_agent import miner, runner
from workforce_agent.review_web import ApiError, ReviewApp, serve
from workforce_agent.vault import Vault

CRED = "erp" + "_" + "user"
SPEC = {
    "machine_id": "PC-WEB",
    "actions": [
        {"kind": "navigate", "url": "https://erp.example.com/login"},
        {"kind": "fill", "selector": 'role=textbox[name="Username"]', "text": "{{FIELD:Username}}"},
        {"kind": "click", "selector": 'role=button[name="Sign in"]'},
    ],
    "skipped": [{"app": "excel.exe", "kind": "click", "element": "Paste", "reason": "desktop"}],
}


@pytest.fixture
def app(tmp_path):
    vault = tmp_path / "vault.json"
    Vault(vault).store(CRED, "not-a-real-value")
    return ReviewApp(tmp_path / "registry", vault)


def test_import_keeps_placeholder_and_blocks_approval(app):
    wf = app.import_spec({"spec": json.loads(json.dumps(SPEC)), "by": "rev"})
    assert wf["needs_review"] and wf["actions"][1]["text"] == "{{FIELD:Username}}"
    assert "field_label" not in json.dumps(wf)
    assert wf["skipped"]
    with pytest.raises(ApiError) as e:
        app.set_status(wf["id"], {"status": "approved", "by": "rev"})
    assert e.value.code == 400


def test_by_is_required(app):
    with pytest.raises(ApiError):
        app.import_spec({"spec": SPEC})


def test_edit_validate_approve_plan_run(app):
    wf = app.import_spec({"spec": json.loads(json.dumps(SPEC)), "by": "rev"})
    acts = wf["actions"]
    acts[1] = {"kind": "fill", "selector": acts[1]["selector"], "credential": "nope"}
    with pytest.raises(ApiError):                       # unknown vault name
        app.save_actions(wf["id"], {"actions": acts, "by": "rev"})
    acts[1]["credential"] = CRED
    saved = app.save_actions(wf["id"], {"actions": acts, "by": "rev"})
    assert saved["status"] == "draft" and saved["edit_history"][0]["by"] == "rev"

    with pytest.raises(ApiError) as e:                  # plan needs approval
        app.make_plan(wf["id"], {"by": "rev"})
    assert e.value.code == 409
    app.set_status(wf["id"], {"status": "approved", "by": "lead"})
    plan = app.make_plan(wf["id"], {"by": "lead"})
    assert plan["risk"] == "high"                       # credential use

    with pytest.raises(ApiError) as e:                  # high risk gate
        app.run_plan(plan["plan_id"], {"by": "lead"})
    assert e.value.code == 409
    app.plan_approval(plan["plan_id"], {"decision": "approved", "by": "lead"})
    run = app.run_plan(plan["plan_id"], {"by": "lead"})
    assert run["status"] == "completed" and run["executor"] == "dry-run"

    with pytest.raises(ApiError) as e:                  # real run off by default
        app.run_plan(plan["plan_id"], {"by": "lead", "executor": "playwright"})
    assert e.value.code == 403

    # editing an approved workflow sends it back to draft
    again = app.save_actions(wf["id"], {"actions": saved["actions"], "by": "rev"})
    assert again["status"] == "draft"
    detail = app.get_workflow(wf["id"])
    assert detail["runs"] and detail["credentials"] == [CRED]
    assert "not-a-real-value" not in json.dumps(detail)


def test_bad_ids_and_steps(app):
    with pytest.raises(ApiError):
        app.get_workflow("../etc/passwd")
    wf = app.import_spec({"spec": json.loads(json.dumps(SPEC)), "by": "rev"})
    with pytest.raises(ApiError):
        app.save_actions(wf["id"], {"actions": [{"kind": "rm -rf"}], "by": "rev"})
    with pytest.raises(ApiError):
        app.save_actions(wf["id"], {"actions": [], "by": "rev"})


def test_http_auth_and_headers(tmp_path):
    token = "t" * 32
    httpd = serve(tmp_path / "registry", port=0, token=token)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        page = urllib.request.urlopen(base + "/")
        assert page.status == 200
        assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/api/workflows")
        assert e.value.code == 401
        req = urllib.request.Request(base + "/api/workflows",
                                     headers={"Authorization": "Bearer " + token})
        assert json.loads(urllib.request.urlopen(req).read())["workflows"] == []
        req = urllib.request.Request(base + "/api/import", data=b"{}", method="POST",
                                     headers={"Authorization": "Bearer " + token,
                                              "Content-Type": "text/plain"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 415
    finally:
        httpd.shutdown()


def test_serve_requires_token(tmp_path, monkeypatch):
    monkeypatch.delenv("WORKFORCE_REVIEW_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        serve(tmp_path, port=0)
