"""Tests for the verification layer (verified.py) — OpenAdapt-style concepts:
post-action read-back, duplicate-submit guard, chain-signed receipts."""
from __future__ import annotations

import json

import pytest

from workforce_agent import runner
from workforce_agent.verified import (
    GENESIS,
    ReceiptChain,
    marker_present,
    observe_readback,
    validate_verification_fields,
)


class FakePage:
    """Minimal page double for read-back probes — mirrors the playwright API
    surface the verification layer touches (locator/query_selector/content)."""

    def __init__(self, selectors=(), text=""):
        self._selectors = set(selectors)
        self._text = text

    def locator(self, sel):
        page = self

        class _L:
            def count(self):
                return 1 if sel in page._selectors else 0

        return _L()

    def query_selector(self, sel):
        return object() if sel in self._selectors else None

    def content(self):
        return self._text


# ------------------------------------------------------------ spec fields

def test_validate_verification_fields_accepts_good_specs():
    validate_verification_fields({
        "kind": "click", "selector": "#submit",
        "verify": {"selector": "#result", "evidence": "same_screen"},
        "success_marker": "#result"})
    validate_verification_fields({
        "kind": "fill", "selector": "#user", "text": "x",
        "verify": {"text": "welcome", "evidence": "system_of_record"}})


@pytest.mark.parametrize("act", [
    {"kind": "click", "selector": "#s", "verify": {}},
    {"kind": "click", "selector": "#s",
     "verify": {"selector": "#r", "evidence": "vibes"}},
    {"kind": "click", "selector": "#s", "success_marker": "  "},
    {"kind": "click", "selector": "#s", "verify": "#r"},
])
def test_validate_verification_fields_rejects_bad(act):
    with pytest.raises(ValueError):
        validate_verification_fields(act)


def test_validate_action_wires_verification_fields():
    # runner.validate_action must accept good verify specs and reject a
    # success_marker on a non-click action (silently-ignored guard = trap)
    runner.validate_action({"kind": "click", "selector": "#s",
                            "verify": {"selector": "#r"}})
    with pytest.raises(ValueError, match="click"):
        runner.validate_action({"kind": "navigate", "url": "https://x.y/z",
                                "success_marker": "#r"})


# ------------------------------------------------------------ read-back

def test_observe_readback_selector():
    page = FakePage(selectors={"#result"})
    obs = observe_readback(page, {"selector": "#result"})
    assert obs["observed"] is True
    assert obs["method"] == "same_screen"
    obs2 = observe_readback(page, {"selector": "#missing",
                                   "evidence": "system_of_record"})
    assert obs2["observed"] is False
    assert obs2["method"] == "system_of_record"


def test_observe_readback_text():
    page = FakePage(text="<html>confirm-ok</html>")
    assert observe_readback(page, {"text": "confirm-ok"})["observed"] is True
    assert observe_readback(page, {"text": "missing"})["observed"] is False


def test_marker_present():
    page = FakePage(selectors={"#done"}, text="all good")
    assert marker_present(page, "#done") is True
    assert marker_present(page, "all good") is True   # text fallback
    assert marker_present(page, "#nope") is False
    assert marker_present(page, "") is False


# ------------------------------------------------------------ receipts

def test_receipt_chain_links_and_verifies(tmp_path):
    path = tmp_path / "receipts.jsonl"
    chain = ReceiptChain(path)
    r1 = chain.append({"kind": "run", "run_id": "run-1", "status": "completed"})
    assert r1["prev_hash"] == GENESIS
    r2 = chain.append({"kind": "run", "run_id": "run-2", "status": "failed"})
    assert r2["prev_hash"] == r1["chain_hash"]
    res = chain.verify_chain()
    assert res["ok"] is True
    assert res["entries"] == 2
    # the chain survives a reload (fresh instance, same file)
    chain2 = ReceiptChain(path)
    assert chain2.verify_chain()["ok"] is True
    assert chain2.head()["run_id"] == "run-2"


def test_receipt_chain_tamper_detected(tmp_path):
    path = tmp_path / "receipts.jsonl"
    chain = ReceiptChain(path)
    chain.append({"kind": "run", "run_id": "run-1", "status": "completed"})
    chain.append({"kind": "run", "run_id": "run-2", "status": "completed"})
    # silently edit the first receipt (flip an audit field)
    lines = path.read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[0])
    rec["status"] = "failed"
    lines[0] = json.dumps(rec, ensure_ascii=False, sort_keys=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res = ReceiptChain(path).verify_chain()
    assert res["ok"] is False
    assert res["broken_at"] == 0


def test_receipt_chain_ed25519(tmp_path):
    pytest.importorskip("cryptography")
    chain = ReceiptChain(tmp_path / "receipts.jsonl")
    r = chain.append({"kind": "run", "run_id": "run-x", "status": "completed"})
    assert r.get("signature")
    assert r.get("pub_key")
    assert (tmp_path / "receipts.key").exists()
    res = chain.verify_chain()
    assert res["ok"] is True
    assert res["signed"] == 1
    # a second receipt reuses the same key and still verifies
    chain.append({"kind": "run", "run_id": "run-y", "status": "completed"})
    assert chain.verify_chain()["signed"] == 2


# ------------------------------------------------------------ runner CLI

def test_runner_cli_verify_chain_empty(tmp_path, capsys):
    rc = runner.main(["verify-chain", "--registry", str(tmp_path / "reg")])
    assert rc == 0
    assert "no receipts yet" in capsys.readouterr().out


def test_runner_cli_integrations(capsys):
    rc = runner.main(["integrations"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "playwright" in out
    assert "openadapt" in out
    assert "robidium-method" in out