"""Workflow miner — turn collected events into workflow drafts.

Phase 2a: deterministic heuristic mining (session segmentation + step
extraction) — no LLM required, fully testable.
Phase 2b (optional): --llm enriches each draft with a natural-language
narrative via an OpenAI-compatible endpoint configured by env:
    WORKFORCE_LLM_BASE_URL, WORKFORCE_LLM_API_KEY, WORKFORCE_LLM_MODEL

Drafts land in a registry directory (JSON + Markdown) for human review:
    workforce-miner mine    --db events.db --registry registry/
    workforce-miner list    --registry registry/
    workforce-miner show    <id> --registry registry/
    workforce-miner approve <id> --note "matches my real workflow"
    workforce-miner reject  <id> --note "wrong ordering"

Only approved workflows may feed the phase-3 automation runner.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

SESSION_GAP_SEC = 15 * 60  # gap between events that starts a new session
MIN_STEPS_FOR_DRAFT = 3
STATUSES = ("draft", "approved", "rejected")


# ---------------------------------------------------------------- load

def load_events(db_path, machine_id: str | None = None,
                since_ts: str | None = None) -> list[dict]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        q = ("SELECT ts, machine_id, app, window_title, idle_sec, url"
             " FROM events")
        cond, params = [], []
        if machine_id:
            cond.append("machine_id = ?")
            params.append(machine_id)
        if since_ts:
            cond.append("ts >= ?")
            params.append(since_ts)
        if cond:
            q += " WHERE " + " AND ".join(cond)
        q += " ORDER BY ts"
        return [dict(r) for r in conn.execute(q, params)]
    finally:
        conn.close()


def _parse_ts(ts: str) -> datetime:
    try:
        dt = datetime.fromisoformat(ts)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- mine

def segment_sessions(events: list[dict], gap_sec: float = SESSION_GAP_SEC) -> list[list[dict]]:
    """Split a time-sorted event list into sessions by inactivity gaps."""
    sessions: list[list[dict]] = []
    current: list[dict] = []
    for ev in events:
        if current:
            gap = (_parse_ts(ev["ts"]) - _parse_ts(current[-1]["ts"])).total_seconds()
            if gap > gap_sec:
                sessions.append(current)
                current = []
        current.append(ev)
    if current:
        sessions.append(current)
    return sessions


def extract_steps(session: list[dict]) -> list[dict]:
    """Collapse consecutive same-app events into steps."""
    steps: list[dict] = []
    for ev in session:
        app = ev["app"]
        title = ev.get("window_title", "")
        url = ev.get("url")
        if steps and steps[-1]["app"] == app:
            st = steps[-1]
            st["count"] += 1
            st["last_ts"] = ev["ts"]
            st["titles"][title] += 1
            if url:
                st["urls"][url] += 1
        else:
            steps.append({
                "app": app,
                "first_ts": ev["ts"],
                "last_ts": ev["ts"],
                "count": 1,
                "titles": Counter({title: 1}),
                "urls": Counter({url: 1}) if url else Counter(),
            })
    for st in steps:
        dur = (_parse_ts(st["last_ts"]) - _parse_ts(st["first_ts"])).total_seconds()
        st["duration_sec"] = round(max(0.0, dur), 1)
        st["titles"] = dict(st["titles"].most_common(3))
        st["urls"] = list(st["urls"].keys())[:2]  # top URLs for the runner plan
    return steps


def build_drafts(machine_id: str, sessions: list[list[dict]],
                 source: str = "heuristic") -> list[dict]:
    """Turn sessions with enough structure into workflow drafts."""
    drafts = []
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    for i, session in enumerate(sessions):
        steps = extract_steps(session)
        if len(steps) < MIN_STEPS_FOR_DRAFT:
            continue
        chain = " -> ".join(
            f"{st['app']}({st['count']})" for st in steps[:8])
        draft = {
            "id": f"wf-{machine_id}-{stamp}-{i + 1:02d}-{uuid.uuid4().hex[:6]}",
            "machine_id": machine_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "status": "draft",
            "source": source,
            "session": {
                "start": session[0]["ts"],
                "end": session[-1]["ts"],
                "events": len(session),
            },
            "summary": chain,
            "steps": [
                {
                    "order": n + 1,
                    "app": st["app"],
                    "titles": st["titles"],
                    "urls": st["urls"],
                    "count": st["count"],
                    "duration_sec": st["duration_sec"],
                }
                for n, st in enumerate(steps)
            ],
        }
        drafts.append(draft)
    return drafts


# ------------------------------------------- routine discovery (Robidium-style)
#
# Method adapted from Robidium (University of Tartu, Apache-2.0; Leno et al.,
# "Discovering Executable Routine Specifications from User Interaction Logs",
# arXiv:2106.13446): frequently repeated event sequences are automation
# candidates; each candidate is assessed for automatability; the candidate
# set is aggregated into non-redundant routines. Our adaptation works on
# metadata-only events (no screen capture) and stops at CANDIDATES — a human
# picks one, codifies it via `workforce-runner design`, and it goes through
# the normal approval gate. Nothing here automates anything by itself.

def _session_tokens(session: list[dict]) -> list[str]:
    """App-token sequence of one session (consecutive same-app collapsed)."""
    return [st["app"] for st in extract_steps(session)]


def _match_with_gaps(seq: list[str], gram: tuple, gap_tol: int):
    """Greedy match of gram inside seq, allowing up to gap_tol skipped tokens
    between gram tokens (users interrupt routines). Returns 'exact', 'gapped'
    or None."""
    n = len(gram)
    i = j = 0
    skipped = 0
    exact = True
    while i < len(seq) and j < n:
        if seq[i] == gram[j]:
            i += 1
            j += 1
        else:
            if skipped >= gap_tol or (len(seq) - i) < (n - j):
                return None
            skipped += 1
            i += 1
            exact = False
    if j < n:
        return None
    return "exact" if exact else "gapped"


def _contains(hay: tuple, needle: tuple) -> bool:
    """True when needle appears as a contiguous subsequence of hay."""
    n, m = len(hay), len(needle)
    return any(hay[i:i + m] == needle for i in range(n - m + 1))


def discover_routines(sessions: list[list[dict]], min_support: int = 2,
                      min_len: int = 3, max_len: int = 8,
                      gap_tol: int = 1, top: int = 20) -> list[dict]:
    """Discover repeatedly performed routines across sessions.

    Pipeline (Robidium adaptation):
    1. each session becomes a sequence of app tokens
    2. candidates = distinct app n-grams (length min_len..max_len); a
       candidate passes when it is observed in >= min_support sessions,
       counting exact AND gap-tolerant matches (interrupted routines)
    3. automatability score = 0.5*support ratio + 0.3*length ratio +
       0.2*match stability (exact contiguous vs gap-tolerant matches)
    4. aggregation: drop candidates contained in a stronger candidate, so the
       output is a non-redundant ranked list
    """
    token_seqs = [_session_tokens(s) for s in sessions]
    token_seqs = [t for t in token_seqs if len(t) >= min_len]
    total = len(token_seqs)
    if total == 0:
        return []
    max_len = max(max_len, min_len)

    # 1+2. distinct n-gram candidates with per-session support
    support: Counter = Counter()
    for seq in token_seqs:
        seen = set()
        for n in range(min_len, min(max_len, len(seq)) + 1):
            for i in range(len(seq) - n + 1):
                seen.add(tuple(seq[i:i + n]))
        support.update(seen)

    # 3. score automatability of every candidate. The gate is the MATCHED
    # count (exact + gap-tolerant occurrences across sessions) — NOT the
    # contiguous-enumeration count, otherwise interrupted routines could
    # never reach min_support.
    results = []
    for gram in support:
        exact_n = gapped_n = 0
        for seq in token_seqs:
            m = _match_with_gaps(seq, gram, gap_tol)
            if m == "exact":
                exact_n += 1
            elif m == "gapped":
                gapped_n += 1
        matched = exact_n + gapped_n
        if matched < min_support:
            continue
        stability = exact_n / matched
        score = round(100 * (0.5 * matched / total
                             + 0.3 * min(len(gram), max_len) / max_len
                             + 0.2 * stability), 1)
        results.append({
            "tokens": list(gram),
            "pattern": " -> ".join(gram),
            "support": matched,
            "sessions": total,
            "support_ratio": round(matched / total, 2),
            "exact": exact_n,
            "gapped": gapped_n,
            "stability": round(stability, 2),
            "length": len(gram),
            "score": score,
        })

    # 4. aggregation — strongest-first, drop contained (redundant) candidates
    results.sort(key=lambda r: (-r["support"], -r["length"], -r["score"]))
    kept: list[dict] = []
    for r in results:
        gram = tuple(r["tokens"])
        if any(_contains(tuple(k["tokens"]), gram) for k in kept):
            continue
        kept.append(r)
        if len(kept) >= top:
            break
    kept.sort(key=lambda r: (-r["score"], -r["support"], -r["length"]))
    for rank, r in enumerate(kept, 1):
        r["rank"] = rank
    return kept


# ---------------------------------------------------------------- llm

def llm_narrative(draft: dict, timeout: float = 90.0) -> str | None:
    """Optional LLM enrichment. Returns Thai narrative or None on any failure."""
    base_url = os.environ.get("WORKFORCE_LLM_BASE_URL", "").strip()
    if not base_url:
        return None
    model = os.environ.get("WORKFORCE_LLM_MODEL", "local-model")
    api_key = os.environ.get("WORKFORCE_LLM_API_KEY", "")
    lines = []
    for st in draft["steps"]:
        titles = ", ".join(st["titles"]) or "(no title)"
        lines.append(
            f"{st['order']}. {st['app']} — {titles} "
            f"({st['count']} events, {st['duration_sec']}s)")
    prompt = (
        "You are a workflow analyst. Below is a sequence of app-usage steps "
        "captured from an employee's screen metadata (no content was recorded).\n\n"
        + "\n".join(lines)
        + "\n\nWrite in Thai: (1) 2-3 sentences describing the likely task, "
        "(2) 3-5 concrete steps to automate it. Plain text, no markdown."
    )
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 500,
        "temperature": 0.2,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions", data=payload,
        headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
        return data["choices"][0]["message"]["content"].strip()
    except Exception:
        return None  # miner must never fail because the LLM is down


# ---------------------------------------------------------------- registry

def _registry_path(registry_dir, wf_id: str) -> Path:
    safe = "".join(c for c in wf_id if c.isalnum() or c in "-_")
    if safe != wf_id:
        raise ValueError(f"invalid workflow id: {wf_id!r}")
    return Path(registry_dir) / f"{wf_id}.json"


def save_draft(registry_dir, draft: dict) -> Path:
    rdir = Path(registry_dir)
    rdir.mkdir(parents=True, exist_ok=True)
    path = _registry_path(rdir, draft["id"])
    path.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path = path.with_suffix(".md")
    md_path.write_text(render_markdown(draft), encoding="utf-8")
    return path


def list_workflows(registry_dir) -> list[dict]:
    rdir = Path(registry_dir)
    if not rdir.exists():
        return []
    out = []
    for p in sorted(rdir.glob("wf-*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        out.append({
            "id": d.get("id"), "machine_id": d.get("machine_id"),
            "status": d.get("status"), "created_at": d.get("created_at"),
            "steps": len(d.get("steps", [])), "summary": d.get("summary", ""),
        })
    return sorted(out, key=lambda x: x.get("created_at") or "", reverse=True)


def show_workflow(registry_dir, wf_id: str) -> dict:
    path = _registry_path(registry_dir, wf_id)
    if not path.exists():
        raise FileNotFoundError(f"workflow not found: {wf_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def set_status(registry_dir, wf_id: str, status: str,
               note: str = "", reviewer: str = "operator") -> dict:
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    draft = show_workflow(registry_dir, wf_id)
    draft["status"] = status
    draft["reviewed_at"] = datetime.now(timezone.utc).isoformat()
    draft["reviewer"] = reviewer
    if note:
        draft["review_note"] = note
    path = _registry_path(registry_dir, wf_id)
    path.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
    path.with_suffix(".md").write_text(render_markdown(draft), encoding="utf-8")
    return draft


def render_markdown(draft: dict) -> str:
    sess = draft.get("session") or {"start": "?", "end": "?", "events": 0}
    lines = [
        f"# Workflow draft: {draft['id']}",
        "",
        f"- machine: {draft['machine_id']}",
        f"- status: **{draft['status']}**",
        f"- source: {draft['source']}",
        f"- session: {sess['start']} -> {sess['end']}"
        f" ({sess['events']} events)",
        f"- summary: {draft['summary']}",
    ]
    if draft.get("narrative"):
        lines += ["", "## LLM narrative", "", draft["narrative"]]
    if draft.get("actions"):
        lines += ["", "## Actions (manual design)", ""]
        for n, a in enumerate(draft["actions"], 1):
            detail = (a.get("url") or a.get("selector")
                      or a.get("app") or a.get("kind"))
            cred = a.get("credential")
            suffix = f" (vault: {cred})" if cred else ""
            lines.append(f"{n}. **{a.get('kind')}** — {detail}{suffix}")
    else:
        lines += ["", "## Steps", ""]
        for st in draft["steps"]:
            titles = ", ".join(st["titles"]) or "(no title)"
            lines.append(
                f"{st['order']}. **{st['app']}** — {titles} "
                f"({st['count']} events, {st['duration_sec']}s)")
    if draft.get("review_note"):
        lines += ["", f"## Review note ({draft.get('reviewer', '?')})", "",
                  draft["review_note"]]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- cli

def cmd_mine(args) -> int:
    from .server import init_db
    init_db(args.db)  # idempotent: ensures schema + url-column migration
    events = load_events(args.db, args.machine)
    if not events:
        print(f"No events in {args.db}" + (f" for machine {args.machine}" if args.machine else ""))
        return 1
    machines = sorted({ev["machine_id"] for ev in events})
    total_drafts = 0
    for machine_id in machines:
        evs = [e for e in events if e["machine_id"] == machine_id]
        sessions = segment_sessions(evs, gap_sec=args.gap_min * 60)
        drafts = build_drafts(machine_id, sessions)
        for draft in drafts:
            if args.llm:
                narrative = llm_narrative(draft)
                if narrative:
                    draft["narrative"] = narrative
                    draft["source"] = "llm"
            save_draft(args.registry, draft)
            total_drafts += 1
            print(f"[draft] {draft['id']}  steps={len(draft['steps'])}  "
                  f"events={draft['session']['events']}")
    if not total_drafts:
        print("No session had enough structure "
              f"(need >= {MIN_STEPS_FOR_DRAFT} steps). Try a longer --gap-min.")
    else:
        print(f"\n{total_drafts} draft(s) saved to {args.registry}/ — review with: "
              f"workforce-miner list --registry {args.registry}")
    return 0


def cmd_routines(args) -> int:
    """Robidium-style routine discovery — ranked automation candidates."""
    from .server import init_db
    init_db(args.db)  # idempotent: ensures schema + url-column migration
    events = load_events(args.db, args.machine)
    if not events:
        print(f"No events in {args.db}")
        return 1
    machines = sorted({ev["machine_id"] for ev in events})
    routines = []
    for machine_id in machines:
        evs = [e for e in events if e["machine_id"] == machine_id]
        sessions = segment_sessions(evs, gap_sec=args.gap_min * 60)
        for r in discover_routines(
                sessions, min_support=args.min_support,
                min_len=args.min_len, max_len=args.max_len,
                gap_tol=args.gap_tol, top=args.top):
            r["machine_id"] = machine_id
            routines.append(r)
    routines.sort(key=lambda r: (-r["score"], -r["support"], -r["length"]))
    routines = routines[:args.top]
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(routines, ensure_ascii=False, indent=2),
                       encoding="utf-8")
    if not routines:
        print(f"No routine candidates (need >= {args.min_support} sessions "
              f"repeating a sequence of >= {args.min_len} app steps). "
              "Try a longer capture period or smaller --min-support/--min-len.")
        return 0
    print(f"{'RANK':<5} {'SCORE':<6} {'SUP':<4} {'LEN':<4} {'STAB':<5} "
          f"{'MACHINE':<16} PATTERN")
    for r in routines:
        print(f"{r['rank']:<5} {r['score']:<6} {r['support']:<4} "
              f"{r['length']:<4} {r['stability']:<5} {r['machine_id']:<16} "
              f"{r['pattern']}")
    if args.json:
        print(f"\nsaved -> {args.json}")
    print("\nCandidates are SUGGESTIONS only — a human picks one, codifies it "
          "and it goes through the normal gate:")
    print("  workforce-runner design spec.json --registry registry/")
    return 0


def cmd_list(args) -> int:
    items = list_workflows(args.registry)
    if not items:
        print(f"No workflows in {args.registry}")
        return 0
    print(f"{'ID':<44} {'STATUS':<9} {'STEPS':<6} MACHINE")
    for it in items:
        print(f"{it['id']:<44} {it['status']:<9} {it['steps']:<6} {it['machine_id']}")
    return 0


def cmd_show(args) -> int:
    draft = show_workflow(args.registry, args.id)
    print(json.dumps(draft, ensure_ascii=False, indent=2))
    return 0


def _make_status_cmd(status: str):
    def run(args) -> int:
        draft = set_status(args.registry, args.id, status,
                           note=args.note or "", reviewer=args.reviewer)
        print(f"{draft['id']} -> {status}")
        return 0
    return run


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="workforce-miner",
                                 description="events -> workflow drafts for human review")
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("mine", help="mine drafts from the event store")
    m.add_argument("--db", required=True)
    m.add_argument("--registry", default="registry")
    m.add_argument("--machine", default=None)
    m.add_argument("--gap-min", type=float, default=15.0,
                   help="minutes of inactivity that ends a session")
    m.add_argument("--llm", action="store_true",
                   help="enrich drafts via OpenAI-compatible endpoint (env config)")

    rt = sub.add_parser(
        "routines",
        help="Robidium-style routine discovery — ranked automation candidates")
    rt.add_argument("--db", required=True)
    rt.add_argument("--machine", default=None)
    rt.add_argument("--gap-min", type=float, default=15.0,
                    help="minutes of inactivity that ends a session")
    rt.add_argument("--min-support", type=int, default=2,
                    help="minimum sessions repeating the sequence")
    rt.add_argument("--min-len", type=int, default=3,
                    help="minimum app steps in a candidate sequence")
    rt.add_argument("--max-len", type=int, default=8,
                    help="maximum app steps in a candidate sequence")
    rt.add_argument("--gap-tol", type=int, default=1,
                    help="tokens allowed between sequence steps (interruptions)")
    rt.add_argument("--top", type=int, default=20)
    rt.add_argument("--json", default=None,
                    help="also write the candidate list to this JSON file")

    l = sub.add_parser("list", help="list workflow drafts")
    l.add_argument("--registry", default="registry")

    s = sub.add_parser("show", help="show one workflow draft (JSON)")
    s.add_argument("id")
    s.add_argument("--registry", default="registry")

    for cmd_name, status in (("approve", "approved"), ("reject", "rejected")):
        p = sub.add_parser(cmd_name, help=f"{status} a workflow draft")
        p.add_argument("id")
        p.add_argument("--registry", default="registry")
        p.add_argument("--note", default="")
        p.add_argument("--reviewer", default="operator")
        p.set_defaults(func=_make_status_cmd(status))

    args = ap.parse_args(argv)
    if args.cmd == "mine":
        return cmd_mine(args)
    if args.cmd == "routines":
        return cmd_routines(args)
    if args.cmd == "list":
        return cmd_list(args)
    if args.cmd == "show":
        return cmd_show(args)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())