"""Data-driven entry against a local mock form (tests/pages/po_form.html)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from workforce_agent import data_entry as de

ROOT = Path(__file__).resolve().parent.parent
import os
CHROME = os.environ.get("WFA_CHROMIUM") or next(
    (str(p) for p in Path("/opt/pw-browsers").glob("chromium-*/chrome-linux*/chrome")), None)
PAGE = ROOT / "tests" / "pages" / "po_form.html"


def _job(tmp_path):
    text = (ROOT / "examples/data_entry/po_job.json").read_text(encoding="utf-8")
    job = json.loads(text)
    job["url"] = PAGE.as_uri()          # works on Windows paths too
    data = tmp_path / "rows.csv"
    shutil.copy(ROOT / "examples/data_entry/po_rows.csv", data)
    return job, data


def test_validate_rejects_bad_rows(tmp_path):
    job, data = _job(tmp_path)
    ok, bad = de.validate(job, de.load_rows(data))
    assert [r["data"]["ref"] for r in ok] == ["REQ-001", "REQ-002", "REQ-003", "REQ-007"]
    errs = {r["row"]: " ".join(r["errors"]) for r in bad}
    assert "item" in errs[5] and "qty" in errs[6] and "ซ้ำ" in errs[7]


def test_approval_bound_to_data(tmp_path):
    job, data = _job(tmp_path)
    with pytest.raises(PermissionError):
        de.check_approval(tmp_path, job, data)
    de.approve(tmp_path, job, data, "reviewer-01")
    de.check_approval(tmp_path, job, data)
    data.write_text(data.read_text(encoding="utf-8") + "REQ-9,x,y,1,1,2026-12-01\n",
                    encoding="utf-8")
    with pytest.raises(PermissionError):
        de.check_approval(tmp_path, job, data)


def test_uncertain_row_blocks_rerun(tmp_path):
    job, data = _job(tmp_path)
    de.approve(tmp_path, job, data, "reviewer-01")
    de.Results(tmp_path).append({"key": "REQ-002", "status": "started"})
    with pytest.raises(de.UncertainRow):
        de.run(job, data, tmp_path, page=None)
    de.resolve(tmp_path, "REQ-002", "done", "reviewer-01", "PR-X")
    assert de.Results(tmp_path).state()["REQ-002"]["status"] == "done"


def test_max_rows(tmp_path):
    job, data = _job(tmp_path)
    job["max_rows"] = 2
    de.approve(tmp_path, job, data, "reviewer-01")
    with pytest.raises(ValueError):
        de.run(job, data, tmp_path, page=None)


def test_run_on_mock_form_and_resume(tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    job, data = _job(tmp_path)
    de.approve(tmp_path, job, data, "reviewer-01")
    with pw.sync_playwright() as p:
        b = p.chromium.launch(**({"executable_path": CHROME} if CHROME else {}))
        page = b.new_context().new_page()
        s = de.run(job, data, tmp_path, page)
        assert (s["done"], s["failed"], s["rejected"]) == (3, 1, 3)
        st = de.Results(tmp_path).state()
        assert st["REQ-001"]["doc_no"] == "PR-DRAFT-0001"
        assert st["REQ-002"]["status"] == "done"     # not masked by duplicate row 7
        assert "100,000" in st["REQ-003"]["detail"]
        # rerun: nothing entered twice
        s2 = de.run(job, data, tmp_path, page)
        assert s2["done"] == 0 and s2["skipped"] == 3
        b.close()
    out = tmp_path / "report.csv"
    assert de.write_report(tmp_path, out) == 7
