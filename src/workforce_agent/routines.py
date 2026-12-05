"""Repetitive routine discovery from recorded UI actions.

Approach follows the robotic-process-mining literature (Leno, Dumas et al.,
"Automated Discovery of Automatable Routines from User Interaction Logs",
and the Apache-2.0 Robidium prototype): 1) normalise each action into a
symbol, 2) segment the unsegmented log into work sessions, 3) mine frequent
contiguous action sequences, 4) rank by *coverage* (how much of the user's
recorded work a routine explains), removing each chosen routine's
occurrences before mining the next. Re-implemented here in plain Python —
no Robidium/SPMF code is used (SPMF is GPL-3).

Output answers: which sequence repeats, how often, how long each run
takes, hours per month, and whether the browser executor can replay it.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from urllib.parse import urlparse

from .recorder import BROWSER_APPS

DEFAULT_MIN_LEN = 3
DEFAULT_MAX_LEN = 25
DEFAULT_MIN_OCCURRENCES = 3
SESSION_GAP_SEC = 900.0          # 15 min without actions = new segment
MAX_STEP_GAP_SEC = 600.0         # steps inside one routine run


def _ts(a: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(str(a.get("ts")))
    except ValueError:
        return None


def symbol(a: dict) -> str:
    """Normalised label: same UI step -> same symbol across repetitions."""
    el = a.get("element") or {}
    name = el.get("name") or el.get("automation_id") or el.get("control_type") or "?"
    where = ""
    if a.get("url"):
        u = urlparse(a["url"])
        where = f"{u.netloc}{u.path}"
    return f"{a.get('kind')}|{str(a.get('app', '')).lower()}|{where}|{name}"


def describe(sym: str) -> str:
    kind, app, where, name = sym.split("|", 3)
    th = {"click": "คลิก", "fill": "กรอก", "select": "เลือก"}.get(kind, kind)
    place = where or app
    return f'{th} "{name}" ({place})'


def segment(actions: list[dict], gap_sec: float = SESSION_GAP_SEC) -> list[list[dict]]:
    """Split the log into work sessions on long gaps (keeps order)."""
    out: list[list[dict]] = []
    last = None
    for a in actions:
        t = _ts(a)
        if t is None:
            continue
        if last is None or (t - last).total_seconds() > gap_sec:
            out.append([])
        out[-1].append(a)
        last = t
    return out


def _collapse(seq: list[dict]) -> list[dict]:
    """Drop immediate repeats (double clicks, repeated focus of one field)."""
    out: list[dict] = []
    for a in seq:
        if out and symbol(out[-1]) == symbol(a):
            continue
        out.append(a)
    return out


MAX_DETOUR_STEPS = 2   # extra actions tolerated inside one run


def _match_at(syms, start, pattern, used, sess_of, max_detour):
    """Positions matching `pattern` from `start`, allowing up to
    `max_detour` inserted actions (same session, unused). None if no match."""
    if syms[start] != pattern[0] or used[start]:
        return None
    pos, j, extra = [start], start + 1, 0
    for want in pattern[1:]:
        while j < len(syms) and sess_of[j] == sess_of[start] and not used[j] \
                and syms[j] != want and extra < max_detour:
            j += 1
            extra += 1
        if j >= len(syms) or sess_of[j] != sess_of[start] or used[j] or syms[j] != want:
            return None
        pos.append(j)
        j += 1
    return pos


def _occurrences(syms, pattern, used, sess_of, max_detour=MAX_DETOUR_STEPS):
    """Non-overlapping matches as (first, last) spans."""
    hits, i = [], 0
    while i < len(syms):
        pos = _match_at(syms, i, pattern, used, sess_of, max_detour)
        if pos:
            hits.append((pos[0], pos[-1]))
            i = pos[-1] + 1
        else:
            i += 1
    return hits


def discover(actions: list[dict], min_len: int = DEFAULT_MIN_LEN,
             max_len: int = DEFAULT_MAX_LEN,
             min_occurrences: int = DEFAULT_MIN_OCCURRENCES,
             top: int = 10) -> list[dict]:
    """Return routines ranked by coverage (most of the user's work first)."""
    sessions = [_collapse(s) for s in segment(actions)]
    flat: list[dict] = []
    sess_of: list[int] = []
    for si, s in enumerate(sessions):
        flat.extend(s)
        sess_of.extend([si] * len(s))
    syms = [symbol(a) for a in flat]
    used = [False] * len(syms)
    total = len(syms) or 1
    days = _span_days(flat)
    routines: list[dict] = []

    while len(routines) < top:
        counts: Counter = Counter()
        for k in range(min_len, max_len + 1):
            for i in range(len(syms) - k + 1):
                if any(used[i:i + k]) or sess_of[i] != sess_of[i + k - 1]:
                    continue
                counts[tuple(syms[i:i + k])] += 1
        # evaluate the most promising candidates only (bounded cost)
        cands = sorted(((c * len(pat), pat) for pat, c in counts.items()
                        if c >= min_occurrences and len(set(pat)) >= 2),
                       reverse=True)[:300]
        best, best_key = None, (0, 0)
        for _, pat in cands:
            hits = _occurrences(syms, pat, used, sess_of)
            key = (len(hits) * len(pat), len(pat))   # coverage, then longer
            if len(hits) >= min_occurrences and key > best_key:
                best, best_key = (pat, hits), key
        best_score = best_key[0]
        if not best:
            break
        pat, hits = best
        durations = []
        for h, e in hits:
            run = flat[h:e + 1]
            t0, t1 = _ts(run[0]), _ts(run[-1])
            gaps_ok = all(
                (_ts(run[j + 1]) - _ts(run[j])).total_seconds() <= MAX_STEP_GAP_SEC
                for j in range(len(run) - 1))
            if t0 and t1 and gaps_ok:
                durations.append(max((t1 - t0).total_seconds(), 1.0))
            for j in range(h, e + 1):
                used[j] = True
        median = sorted(durations)[len(durations) // 2] if durations else 0.0
        per_week = len(hits) / (days / 5.0)        # 5 working days/week
        apps = sorted({s.split("|")[1] for s in pat})
        routines.append({
            "rank": len(routines) + 1,
            "length": len(pat),
            "occurrences": len(hits),
            "coverage": round(best_score / total, 3),
            "median_sec": round(median, 1),
            "per_week": round(per_week, 1),
            "hours_per_month": round(per_week * 4.33 * median / 3600.0, 2),
            "apps": apps,
            "replayable": "full" if set(apps) <= BROWSER_APPS
                          else ("partial" if set(apps) & BROWSER_APPS else "none"),
            "steps": [describe(s) for s in pat],
            "symbols": list(pat),
            "example": _example(flat, syms, pat, hits),
        })
    return routines


def _example(flat, syms, pat, hits) -> list[dict]:
    """A clean run of the routine (detour steps removed) for spec export."""
    h, e = hits[0]
    out, k = [], 0
    for j in range(h, e + 1):
        if k < len(pat) and syms[j] == pat[k]:
            out.append(dict(flat[j]))
            k += 1
    return out


def _span_days(flat: list[dict]) -> float:
    """Recording span in *working* days (distinct active dates), so that
    weekends and days off do not dilute the weekly rate."""
    dates = {t.date() for t in (_ts(a) for a in flat) if t}
    return float(max(len(dates), 1))


def format_report(routines: list[dict]) -> str:
    if not routines:
        return ("ยังไม่พบงานที่ทำซ้ำ (ต้องมีลำดับเดิมอย่างน้อย "
                f"{DEFAULT_MIN_OCCURRENCES} ครั้ง) — เก็บข้อมูลเพิ่มอีกสักระยะ")
    rep = {"full": "ได้ทั้งหมด", "partial": "บางส่วน", "none": "ยังไม่ได้"}
    lines = ["งานที่ทำซ้ำ (เรียงตามสัดส่วนงานที่อธิบายได้)", ""]
    for r in routines:
        lines.append(
            f"#{r['rank']}  {r['occurrences']} ครั้ง  (~{r['per_week']}/สัปดาห์)  "
            f"ครั้งละ ~{r['median_sec'] / 60:.1f} นาที  "
            f"≈ {r['hours_per_month']} ชม./เดือน  "
            f"ครอบคลุม {r['coverage'] * 100:.0f}% ของงานที่บันทึก  "
            f"bot ทำแทน: {rep[r['replayable']]}")
        for i, s in enumerate(r["steps"], 1):
            lines.append(f"     {i:>2}. {s}")
        lines.append("")
    lines.append("สร้าง spec จากงานที่เลือก: workforce-agent routines --export <rank> --out spec.json")
    return "\n".join(lines)
