"""Tiny ingest API for local end-to-end testing (NOT production).

Accepts POST /ingest with a bearer token, appends events to a JSONL file.

Usage (CLI args win over env vars, so startup is deterministic):
    python tools/mock_ingest_server.py --token *** --port 8778 --out received.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class Handler(BaseHTTPRequestHandler):
    # set by main() before the server starts
    token = ""
    out_path = Path("received.jsonl")

    def do_POST(self):
        if self.token and self.headers.get("Authorization") != f"Bearer {self.token}":
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length", 0))
        try:
            data = json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            self.send_response(400)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        events = data.get("events", [])
        with open(self.out_path, "a", encoding="utf-8") as f:
            for ev in events:
                row = {"machine_id": data.get("machine_id", "?")}
                row.update(ev)
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        body = json.dumps({"status": "accepted", "count": len(events)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002 — silence request logs
        pass


def main():
    ap = argparse.ArgumentParser(description="mock ingest server for e2e tests")
    ap.add_argument("--token", default=os.environ.get("MOCK_INGEST_TOKEN", ""),
                    help="required bearer token (empty = auth disabled)")
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("MOCK_INGEST_PORT", "8778")))
    ap.add_argument("--out", default=os.environ.get("MOCK_INGEST_OUT", "received.jsonl"))
    args = ap.parse_args()

    Handler.token = args.token
    Handler.out_path = Path(args.out)
    print(f"mock ingest on 127.0.0.1:{args.port} -> {args.out} "
          f"(auth={'on' if args.token else 'off'})", flush=True)
    HTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()