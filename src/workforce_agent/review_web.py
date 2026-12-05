"""Review web UI for supervisors — review, edit, approve and test workflows.

    export WORKFORCE_REVIEW_TOKEN="$(openssl rand -hex 24)"
    workforce-review serve --registry registry/ --vault vault.json --port 8780

Open http://127.0.0.1:8780 and enter the token. Pilot-grade: stdlib only;
put it behind the company reverse proxy (TLS) before opening it to the LAN.

Safety rules enforced server-side (the page cannot bypass them):
- every /api call needs the bearer token; every change records WHO (`by`);
- editing a workflow's steps puts it back to `draft` (must be re-approved)
  and is kept in an edit history;
- steps are validated with the runner's schema; `{{FIELD:...}}` placeholders
  are refused, credentials are vault NAMES chosen from the vault list;
- plans need an approved workflow; high-risk plans need a human approval;
- the web runs only the dry-run executor unless started with
  --allow-real-run (real browser runs stay an explicit operator decision).
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import miner, runner

MAX_BODY = 1_000_000
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
STATIC = Path(__file__).with_name("review_static")


class ApiError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _by(body: dict) -> str:
    by = str(body.get("by") or "").strip()
    if not by:
        raise ApiError(400, "กรุณาใส่ชื่อผู้ตรวจ (by)")
    return by[:100]


def _id(value: str) -> str:
    if not ID_RE.match(value or ""):
        raise ApiError(400, "invalid id")
    return value


class ReviewApp:
    """All API logic, independent from HTTP so it can be unit-tested."""

    def __init__(self, registry, vault_path=None, allow_real_run=False):
        self.registry = Path(registry)
        self.vault_path = Path(vault_path) if vault_path else None
        self.allow_real_run = allow_real_run

    # -- helpers
    def _wf(self, wf_id):
        try:
            return miner.show_workflow(self.registry, _id(wf_id))
        except FileNotFoundError:
            raise ApiError(404, "ไม่พบ workflow")

    def credentials(self) -> list[str]:
        if not self.vault_path or not self.vault_path.exists():
            return []
        from .vault import Vault
        return Vault(self.vault_path).names()

    def _check_credentials(self, actions):
        names = set(self.credentials())
        for a in actions:
            cred = a.get("credential")
            if cred and cred not in names:
                raise ApiError(400, f"ขั้นที่ {a.get('order')}: ไม่มี credential "
                                    f"'{cred}' ใน vault")

    # -- read
    def list_workflows(self):
        return {"workflows": miner.list_workflows(self.registry),
                "allow_real_run": self.allow_real_run}

    def get_workflow(self, wf_id):
        wf = self._wf(wf_id)
        plans = [p for p in runner.list_plans(self.registry)
                 if p["workflow_id"] == wf["id"]]
        for p in plans:
            full = runner.load_plan(self.registry, p["plan_id"])
            p["risk_reasons"] = full.get("risk_reasons", [])
            p["approval"] = full.get("approval")
        runs = [r for r in runner.read_runs(self.registry)
                if r.get("workflow_id") == wf["id"]]
        return {"workflow": wf, "plans": plans, "runs": runs[-20:][::-1],
                "credentials": self.credentials()}

    def runs(self):
        return {"runs": runner.read_runs(self.registry)[-100:][::-1],
                "feedback": runner.feedback(self.registry)}

    # -- write
    def set_status(self, wf_id, body):
        status = body.get("status")
        if status not in ("approved", "rejected"):
            raise ApiError(400, "status must be approved or rejected")
        wf = self._wf(wf_id)
        if status == "approved" and wf.get("actions"):
            try:
                runner.validate_actions([dict(a) for a in wf["actions"]])
            except ValueError as exc:
                raise ApiError(400, f"ยังอนุมัติไม่ได้: {exc}")
        return miner.set_status(self.registry, wf["id"], status,
                                note=str(body.get("note") or "")[:500],
                                reviewer=_by(body))

    def save_actions(self, wf_id, body):
        by = _by(body)
        wf = self._wf(wf_id)
        actions = body.get("actions")
        if isinstance(actions, list):
            actions = [{k: v for k, v in a.items() if v not in (None, "")}
                       if isinstance(a, dict) else a for a in actions]
        try:
            runner.validate_actions(actions)
        except ValueError as exc:
            raise ApiError(400, str(exc))
        self._check_credentials(actions)
        history = wf.setdefault("edit_history", [])
        history.append({"by": by, "at": datetime.now(timezone.utc).isoformat(),
                        "from_status": wf.get("status"),
                        "steps_before": len(wf.get("actions") or [])})
        wf["actions"] = actions
        wf["summary"] = " -> ".join(str(a.get("kind")) for a in actions)[:160]
        wf["status"] = "draft"          # any edit needs a fresh approval
        wf.pop("reviewed_at", None)
        miner.save_draft(self.registry, wf)
        return wf

    def import_spec(self, body):
        by = _by(body)
        spec = body.get("spec")
        if isinstance(spec, dict):
            spec = dict(spec)
            spec.setdefault("note", f"imported by {by}")
            # placeholders are allowed on import (the editor fixes them):
            # stash them as empty fills the reviewer must complete
            for a in spec.get("actions") or []:
                if isinstance(a, dict) and "{{FIELD:" in str(a.get("text") or ""):
                    a["field_label"] = str(a.pop("text"))[8:-2]
                    a["text"] = "__TODO__"
        try:
            draft = runner.create_design(self.registry, spec)
        except ValueError as exc:
            raise ApiError(400, str(exc))
        # put the placeholders back: approval stays blocked until edited
        todo = [a for a in draft["actions"] if "field_label" in a]
        for a in todo:
            a["text"] = "{{FIELD:" + a.pop("field_label") + "}}"
        if todo:
            draft["needs_review"] = True
            miner.save_draft(self.registry, draft)
        return draft

    def make_plan(self, wf_id, body):
        _by(body)
        wf = self._wf(wf_id)
        if wf.get("status") != "approved":
            raise ApiError(409, "ต้องอนุมัติ workflow ก่อนสร้างแผน")
        plan = runner.build_plan(wf)
        runner.save_plan(self.registry, plan)
        return plan

    def plan_approval(self, plan_id, body):
        decision = body.get("decision")
        try:
            return runner.set_approval(self.registry, _id(plan_id), decision,
                                       by=_by(body),
                                       note=str(body.get("note") or "")[:500])
        except FileNotFoundError:
            raise ApiError(404, "ไม่พบแผน")
        except ValueError as exc:
            raise ApiError(400, str(exc))

    def run_plan(self, plan_id, body):
        _by(body)
        executor = body.get("executor") or "dry-run"
        if executor != "dry-run" and not self.allow_real_run:
            raise ApiError(403, "หน้าเว็บนี้รันได้เฉพาะ dry-run "
                                "(เปิด --allow-real-run เพื่อรันจริง)")
        try:
            return runner.run_workflow(self.registry, _id(plan_id), executor,
                                       vault_path=self.vault_path)
        except FileNotFoundError:
            raise ApiError(404, "ไม่พบแผน")
        except PermissionError as exc:
            raise ApiError(409, str(exc))
        except runner.NotAvailableError as exc:
            raise ApiError(400, str(exc))

    # -- routing
    def dispatch(self, method: str, path: str, body: dict | None):
        parts = [p for p in path.split("/") if p][1:]   # drop "api"
        if method == "GET":
            if parts == ["workflows"]:
                return self.list_workflows()
            if len(parts) == 2 and parts[0] == "workflows":
                return self.get_workflow(parts[1])
            if parts == ["runs"]:
                return self.runs()
            if parts == ["credentials"]:
                return {"credentials": self.credentials()}
        if method == "POST":
            body = body or {}
            if parts == ["import"]:
                return self.import_spec(body)
            if len(parts) == 3 and parts[0] == "workflows":
                fn = {"status": self.set_status, "actions": self.save_actions,
                      "plan": self.make_plan}.get(parts[2])
                if fn:
                    return fn(parts[1], body)
            if len(parts) == 3 and parts[0] == "plans":
                fn = {"approval": self.plan_approval,
                      "run": self.run_plan}.get(parts[2])
                if fn:
                    return fn(parts[1], body)
        raise ApiError(404, "not found")


def make_handler(app: ReviewApp, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "workforce-review"

        def _headers(self, code, ctype, length):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "frame-ancestors 'none'")
            self.end_headers()

        def _json(self, code, obj):
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._headers(code, "application/json; charset=utf-8", len(data))
            self.wfile.write(data)

        def _authorized(self):
            got = self.headers.get("Authorization", "")
            return hmac.compare_digest(got.encode(), f"Bearer {token}".encode())

        def _api(self, method):
            if not self._authorized():
                return self._json(401, {"error": "unauthorized"})
            body = None
            if method == "POST":
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    return self._json(413, {"error": "body too large"})
                if "application/json" not in self.headers.get("Content-Type", ""):
                    return self._json(415, {"error": "JSON only"})
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except json.JSONDecodeError:
                    return self._json(400, {"error": "invalid JSON"})
                if not isinstance(body, dict):
                    return self._json(400, {"error": "body must be an object"})
            try:
                self._json(200, app.dispatch(method, self.path.split("?")[0], body))
            except ApiError as exc:
                self._json(exc.code, {"error": str(exc)})
            except Exception as exc:  # never leak a traceback to the page
                self.log_error("api error: %r", exc)
                self._json(500, {"error": "internal error"})

        def do_GET(self):
            path = self.path.split("?")[0]
            if path.startswith("/api/"):
                return self._api("GET")
            if path == "/favicon.ico":
                self._headers(204, "image/x-icon", 0)
                return
            name = {"/": "index.html", "/app.js": "app.js",
                    "/style.css": "style.css"}.get(path)
            if not name:
                return self._json(404, {"error": "not found"})
            data = (STATIC / name).read_bytes()
            ctype = {"html": "text/html", "js": "text/javascript",
                     "css": "text/css"}[name.rsplit(".", 1)[1]]
            self._headers(200, ctype + "; charset=utf-8", len(data))
            self.wfile.write(data)

        def do_POST(self):
            if self.path.startswith("/api/"):
                return self._api("POST")
            self._json(404, {"error": "not found"})

        def log_message(self, format, *args):  # noqa: A002
            pass

    return Handler


def serve(registry, port=8780, host="127.0.0.1", vault_path=None,
          allow_real_run=False, token=None):
    token = token or os.environ.get("WORKFORCE_REVIEW_TOKEN", "")
    if len(token) < 16:
        raise SystemExit("set WORKFORCE_REVIEW_TOKEN (>= 16 chars) before serving")
    app = ReviewApp(registry, vault_path, allow_real_run)
    httpd = ThreadingHTTPServer((host, port), make_handler(app, token))
    return httpd


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="workforce-review",
                                 description="Review web UI for workflows")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--registry", default="registry")
    s.add_argument("--vault", default="", help="vault file (names are listed, "
                                               "values never leave the server)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8780)
    s.add_argument("--allow-real-run", action="store_true",
                   help="allow the page to run the Playwright executor")
    args = ap.parse_args(argv)
    httpd = serve(args.registry, args.port, args.host, args.vault or None,
                  args.allow_real_run)
    print(f"[review] http://{args.host}:{args.port}  registry={args.registry}  "
          f"real-run={'ON' if args.allow_real_run else 'off (dry-run only)'}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
