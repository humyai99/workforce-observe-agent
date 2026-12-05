"""Data-driven entry: fill a web form once per row of a CSV file.

Flow (each step enforced in code):
  validate -> preview -> approve (named person, bound to job+data hash)
  -> run row by row -> read-back verify -> capture document number -> report

Safety rules:
- rows that fail validation are never entered;
- run refuses without an approval that matches the exact job + data bytes;
- max_rows caps one batch (default 50);
- every row result is appended to results.jsonl BEFORE and AFTER submit, so
  a rerun skips rows already done and STOPS on a row whose outcome is unknown
  (started but never finished) instead of guessing and entering it twice;
- no scheduling: a person starts every run.

Job file (JSON):
  {"name": "...", "url": "file:///.../form.html", "key": "po_ref",
   "max_rows": 50,
   "columns": {"po_ref": {"required": true, "unique": true},
               "qty": {"type": "int", "min": 1}, "price": {"type": "number"},
               "date": {"type": "date"}},
   "steps": [{"kind": "fill", "selector": "#qty", "value": "{{qty}}"},
             {"kind": "select", "selector": "#vendor", "value": "{{vendor}}"},
             {"kind": "click", "selector": "#save"}],
   "verify": [{"selector": "#qty", "column": "qty"}],      # read back BEFORE save
   "capture": {"selector": "#doc-no", "as": "doc_no"},     # read AFTER save
   "error_selector": "#error"}
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path

PLACEHOLDER = re.compile(r"\{\{\s*([^}]+?)\s*\}\}")
DEFAULT_MAX_ROWS = 50


# ---------------------------------------------------------------- load

def load_rows(path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [{k.strip(): (v or "").strip() for k, v in r.items() if k}
                for r in csv.DictReader(f)]


def fingerprint(job: dict, data_path) -> str:
    h = hashlib.sha256(json.dumps(job, sort_keys=True, ensure_ascii=False).encode())
    h.update(Path(data_path).read_bytes())
    return h.hexdigest()


# ---------------------------------------------------------------- validate

def _check(value: str, rule: dict) -> str | None:
    if not value:
        return "ว่าง" if rule.get("required") else None
    t = rule.get("type")
    try:
        if t == "int":
            n = int(value)
        elif t == "number":
            n = float(value.replace(",", ""))
        elif t == "date":
            date.fromisoformat(value)
            n = None
        else:
            n = None
    except ValueError:
        return f"รูปแบบไม่ใช่ {t}"
    if n is not None:
        if "min" in rule and n < rule["min"]:
            return f"น้อยกว่า {rule['min']}"
        if "max" in rule and n > rule["max"]:
            return f"มากกว่า {rule['max']}"
    if "choices" in rule and value not in rule["choices"]:
        return "ไม่อยู่ในตัวเลือก"
    return None


def validate(job: dict, rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return (ok_rows, rejected). Each item: {"row": n, "data", "errors"}."""
    cols = job.get("columns", {})
    used = {m for s in job.get("steps", [])
            for m in PLACEHOLDER.findall(str(s.get("value", "")))}
    seen: dict[str, set] = {c: set() for c, r in cols.items() if r.get("unique")}
    ok, bad = [], []
    for i, row in enumerate(rows, start=2):          # row 1 = header
        errs = [f"ไม่มีคอลัมน์ {c}" for c in sorted(used) if c not in row]
        for c, rule in cols.items():
            e = _check(row.get(c, ""), rule)
            if e:
                errs.append(f"{c}: {e}")
            if c in seen and row.get(c):
                if row[c] in seen[c]:
                    errs.append(f"{c}: ค่าซ้ำในไฟล์")
                seen[c].add(row[c])
        (bad if errs else ok).append({"row": i, "data": row, "errors": errs})
    return ok, bad


def fill_template(text: str, row: dict) -> str:
    return PLACEHOLDER.sub(lambda m: row.get(m.group(1), ""), str(text))


def preview(job: dict, ok: list[dict], bad: list[dict]) -> str:
    lines = [f"งาน: {job.get('name', '')}",
             f"แถวที่ผ่าน: {len(ok)}   แถวที่ไม่ผ่าน (จะไม่ถูกกรอก): {len(bad)}", ""]
    for r in bad:
        lines.append(f"  ✗ แถว {r['row']}: " + "; ".join(r["errors"]))
    if bad:
        lines.append("")
    for r in ok:
        parts = [f"{s['selector']}←{fill_template(s['value'], r['data'])}"
                 for s in job["steps"] if s["kind"] in ("fill", "select")]
        lines.append(f"  ✓ แถว {r['row']}: " + ", ".join(parts))
    return "\n".join(lines)


# ---------------------------------------------------------------- approval

def approve(workdir, job: dict, data_path, by: str) -> dict:
    if not by.strip():
        raise ValueError("ต้องระบุชื่อผู้อนุมัติ")
    rec = {"by": by.strip(), "at": datetime.now(timezone.utc).isoformat(),
           "fingerprint": fingerprint(job, data_path)}
    Path(workdir).mkdir(parents=True, exist_ok=True)
    (Path(workdir) / "approval.json").write_text(
        json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    return rec


def check_approval(workdir, job: dict, data_path) -> dict:
    p = Path(workdir) / "approval.json"
    if not p.exists():
        raise PermissionError("ยังไม่มีการอนุมัติ")
    rec = json.loads(p.read_text(encoding="utf-8"))
    if rec.get("fingerprint") != fingerprint(job, data_path):
        raise PermissionError("ไฟล์งานหรือข้อมูลเปลี่ยนหลังอนุมัติ ต้องอนุมัติใหม่")
    return rec


# ---------------------------------------------------------------- results

class Results:
    def __init__(self, workdir):
        self.path = Path(workdir) / "results.jsonl"

    def all(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(l) for l in self.path.read_text(encoding="utf-8").splitlines() if l]

    def state(self) -> dict[str, dict]:
        """Latest record per key."""
        out: dict[str, dict] = {}
        for r in self.all():
            out[r["key"]] = r
        return out

    def append(self, rec: dict) -> None:
        rec = dict(rec, at=datetime.now(timezone.utc).isoformat())
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


class UncertainRow(RuntimeError):
    pass


class Rejected(RuntimeError):
    """The target system showed an error message: outcome is known."""


# ---------------------------------------------------------------- run

def run(job: dict, data_path, workdir, page, timeout_ms: int = 5000,
        on_row=None) -> dict:
    """Enter every validated row not yet done. `page` is a Playwright page."""
    from .browser_executor import PlaywrightExecutor, check_url

    approval = check_approval(workdir, job, data_path)
    ok, bad = validate(job, load_rows(data_path))
    limit = int(job.get("max_rows", DEFAULT_MAX_ROWS))
    if len(ok) > limit:
        raise ValueError(f"{len(ok)} แถว เกินจำนวนสูงสุดต่อรอบ ({limit})")
    key_col = job["key"]
    res = Results(workdir)
    state = res.state()
    for r in ok:                                   # refuse before touching anything
        st = state.get(r["data"][key_col], {}).get("status")
        if st == "started":
            raise UncertainRow(
                f"แถว {r['row']} ({r['data'][key_col]}) เริ่มกรอกแล้วแต่ไม่รู้ผล "
                "ให้คนตรวจในระบบก่อน แล้วใช้คำสั่ง resolve")
    resolver = PlaywrightExecutor(timeout_ms=timeout_ms)
    summary = {"approved_by": approval["by"], "done": 0, "failed": 0,
               "skipped": 0, "rejected": len(bad)}
    for r in bad:
        # own key per file row: a rejected duplicate must never mask the
        # result of the valid row that shares its business key
        res.append({"key": f"rejected-row-{r['row']}", "ref": r["data"].get(key_col, ""),
                    "row": r["row"], "status": "rejected", "detail": "; ".join(r["errors"])})
    for r in ok:
        row, key = r["data"], r["data"][key_col]
        if state.get(key, {}).get("status") == "done":
            summary["skipped"] += 1
            continue
        page.goto(check_url(job["url"]))
        try:
            submitted = False
            for s in job["steps"]:
                if s["kind"] == "click" and not submitted and s.get("submit", True):
                    _verify(job, row, page, resolver)          # read back first
                    res.append({"key": key, "row": r["row"], "status": "started"})
                    submitted = True
                target, sel = resolver._resolve_selector(page, s)
                loc = target.locator(sel)
                if s["kind"] == "fill":
                    loc.fill(fill_template(s["value"], row))
                elif s["kind"] == "select":
                    loc.select_option(label=fill_template(s["value"], row))
                elif s["kind"] == "click":
                    loc.click()
            doc = _outcome(job, page, timeout_ms)
            res.append({"key": key, "row": r["row"], "status": "done", "doc_no": doc})
            summary["done"] += 1
        except Exception as exc:
            msg = str(exc).splitlines()[0][:200]
            if submitted and not isinstance(exc, Rejected):
                # pressed save but outcome unknown: stop, never guess
                raise UncertainRow(f"แถว {r['row']} ({key}) กดบันทึกแล้วแต่ไม่รู้ผล: {msg}")
            res.append({"key": key, "row": r["row"], "status": "failed", "detail": msg})
            summary["failed"] += 1
        if on_row:
            on_row(r, res.state()[key])
    return summary


def _verify(job, row, page, resolver) -> None:
    for v in job.get("verify", []):
        target, sel = resolver._resolve_selector(page, v)
        got = target.locator(sel).input_value().strip()
        want = row.get(v["column"], "")
        if got != want:
            raise ValueError(f"ตรวจค่าไม่ตรง {v['column']}: กรอก {want!r} ได้ {got!r}")


def _outcome(job, page, timeout_ms) -> str:
    cap, err = job.get("capture"), job.get("error_selector")
    sels = [s for s in (cap and cap["selector"], err) if s]
    import time
    deadline = time.monotonic() + timeout_ms / 1000.0
    while not any(page.locator(x).first.is_visible() for x in sels):
        if time.monotonic() >= deadline:
            raise TimeoutError("ไม่เห็นผลลัพธ์หลังกดบันทึก")
        page.wait_for_timeout(200)
    if err and page.locator(err).is_visible():
        raise Rejected("ระบบปฏิเสธ: " + page.locator(err).inner_text().strip())
    return page.locator(cap["selector"]).inner_text().strip() if cap else ""


def resolve(workdir, key: str, status: str, by: str, doc_no: str = "") -> None:
    """A person checked the target system and records the true outcome."""
    if status not in ("done", "failed"):
        raise ValueError("status ต้องเป็น done หรือ failed")
    Results(workdir).append({"key": key, "status": status, "doc_no": doc_no,
                             "detail": f"ยืนยันโดย {by}"})


def write_report(workdir, out_path) -> int:
    rows = list(Results(workdir).state().values())
    with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "ref", "row", "status", "doc_no", "detail", "at"])
        for r in rows:
            w.writerow([r.get(k, "") for k in ("key", "ref", "row", "status", "doc_no", "detail", "at")])
    return len(rows)


# ---------------------------------------------------------------- cli

def _load_job(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv=None) -> int:
    import argparse

    from .cli import _utf8_console
    _utf8_console()
    ap = argparse.ArgumentParser(prog="workforce-entry",
                                 description="กรอกข้อมูลจากไฟล์ CSV ทีละแถว (ต้องอนุมัติก่อนรัน)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "approve", "run"):
        p = sub.add_parser(name)
        p.add_argument("job")
        p.add_argument("data")
        p.add_argument("--workdir", default="entry-work")
        if name == "approve":
            p.add_argument("--by", required=True)
        if name == "run":
            p.add_argument("--headed", action="store_true")
            p.add_argument("--slow-mo", type=int, default=0)
    p = sub.add_parser("resolve")
    p.add_argument("key")
    p.add_argument("--status", required=True, choices=["done", "failed"])
    p.add_argument("--by", required=True)
    p.add_argument("--doc-no", default="")
    p.add_argument("--workdir", default="entry-work")
    p = sub.add_parser("report")
    p.add_argument("--workdir", default="entry-work")
    p.add_argument("--out", default="entry-report.csv")
    a = ap.parse_args(argv)

    if a.cmd == "check":
        job = _load_job(a.job)
        print(preview(job, *validate(job, load_rows(a.data))))
        return 0
    if a.cmd == "approve":
        job = _load_job(a.job)
        ok, bad = validate(job, load_rows(a.data))
        print(preview(job, ok, bad))
        rec = approve(a.workdir, job, a.data, a.by)
        print(f"\nอนุมัติโดย {rec['by']} ({len(ok)} แถว)")
        return 0
    if a.cmd == "resolve":
        resolve(a.workdir, a.key, a.status, a.by, a.doc_no)
        return 0
    if a.cmd == "report":
        print(f"เขียนรายงาน {write_report(a.workdir, a.out)} แถว -> {a.out}")
        return 0

    job = _load_job(a.job)
    try:
        check_approval(a.workdir, job, a.data)
    except PermissionError as exc:
        print(f"ไม่รัน: {exc}")
        return 2
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not a.headed, slow_mo=a.slow_mo)
        page = browser.new_page()
        try:
            s = run(job, a.data, a.workdir, page,
                    on_row=lambda r, st: print(f"  แถว {r['row']} {st['key']}: "
                                               f"{st['status']} {st.get('doc_no') or st.get('detail', '')}"))
        except UncertainRow as exc:
            print(f"หยุด: {exc}")
            return 3
        finally:
            browser.close()
    print(f"สำเร็จ {s['done']}  ล้มเหลว {s['failed']}  ข้าม(ทำแล้ว) {s['skipped']}  "
          f"ไม่ผ่านตรวจ {s['rejected']}  อนุมัติโดย {s['approved_by']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
