# workforce-observe-agent

Privacy-first endpoint observation agent — เฟสแรกของแพลตฟอร์ม
**observe → learn → automate** สำหรับแปลงงานที่ทำซ้ำของพนักงานเป็น workflow
ที่ AI รันแทนได้ในอนาคต

โปรแกรมนี้รันบนเครื่องผู้ใช้ (Windows) และเก็บเฉพาะ **metadata** การใช้งาน:
app ไหนเปิดอยู่, หน้าต่างอะไร, สถานะ idle — เพื่อวิเคราะห์ว่าคนทำงานอะไรซ้ำๆ
และควร automatize ส่วนไหน **ไม่เก็บ keystroke, ไม่ record จอ, ไม่แตะ password**

> สถานะ: ครบทุกเฟส — เฟส 1 (endpoint agent) + เฟส 1.5 (browser URL capture)
> + เฟส 2 (ingest server + workflow miner) + เฟส 3 (automation runner + Playwright
> browser executor + manual design + opt-in video recording) + เฟส 3.5
> (verification layer จาก OpenAdapt + routine discovery จาก Robidium)
> คู่มือวิธีใช้ฉบับเต็ม (ไทย): [docs/usage.md](docs/usage.md) |
> การเชื่อมต่อกับภายนอก: [docs/integrations.md](docs/integrations.md) |
> รายการที่เหลือ: ดู [Roadmap](#roadmap)

---

## ภาษาไทย

### สิ่งที่จะเก็บ / ไม่เก็บ

| เก็บ | ไม่เก็บ |
|---|---|
| ชื่อ app ที่ foreground | keystroke / keyboard buffer |
| ชื่อหน้าต่าง (window title) | password / OTP / fields ที่อ่อนไหว (drop อัตโนมัติ) |
| สถานะ idle (ไม่มี input > N นาที) | clipboard |
| URL browser — เฉพาะ scheme+host+path (ตัด query/fragment เสมอ) | เสียง, screen recording |
| click/scroll metadata (แผน phase ถัดไป) | เนื้อหาไฟล์ / เอกสารที่เปิด |

### การติดตั้ง (Windows, Python 3.10+)

```powershell
pip install -e ".[windows]"

# 1. ผู้ใช้ยอมรับการเก็บข้อมูลเอง (ทำครั้งเดียว, มี timestamp ไว้เป็นหลักฐาน)
workforce-agent consent --grant

# 2. ตั้งค่า (แก้ deny_apps ตามความเหมาะสม)
copy config.example.yaml config.yaml

# 3. เริ่มเก็บข้อมูล (Ctrl+C เพื่อหยุด)
workforce-agent run --config config.yaml

# 4. ดูสรุปว่าใช้ app อะไรบ้าง
workforce-agent view

# 5. ถอนความยินยอมเมื่อไหร่ก็หยุดได้ทันที
workforce-agent consent --revoke
```

### การใช้งานจริง (pilot)

1. รันบนเครื่องตัวเอง 1 สัปดาห์ก่อน — ตรวจว่าข้อมูลพอสรุป workflow ได้ไหม
2. ขยายไปเครื่อง staff ที่ **สมัครใจ** 3-5 คน พร้อม consent form ที่ผ่าน Legal
3. ส่งเข้า Ingest API ได้เมื่อพร้อม: ตั้ง `ingest_url` ใน config + env
   `WORKFORCE_AGENT_TOKEN` แล้วรัน `workforce-agent upload`
   (หรือตั้ง Task Scheduler เรียกทุกชั่วโมง)

### หลัก Privacy ที่อยู่ในโค้ด

- **Consent gate** — agent ปฏิเสธการทำงานถ้าไม่มี `consent.json`
- **Deny list** — app ใน `deny_apps` (เช่น TeamViewer, AnyDesk) ไม่ถูกเก็บ
- **Sensitive window filter** — หน้าต่างที่มีคำว่า password/otp/รหัสผ่าน/บัตรเครดิต
  จะถูก drop ก่อนเขียนลง disk เสมอ
- **Browser URL sanitization (เฟส 1.5)** — เปิดด้วย `capture_browser_url: true`
  ใน config; URL ถูกตัด query/fragment/userinfo ก่อนลง disk และถูก sanitize
  ซ้ำอีกครั้งฝั่ง server (defense in depth) — path ที่มีคำว่า sensitive
  จะถูกทิ้งทั้ง field
- **Retention** — ไฟล์ event เก่ากว่า `retention_days` ถูกลบอัตโนมัติ (`prune`)
- **Local-first** — ค่าเริ่มต้นไม่ส่งออกข้อมูลใดๆ ออกนอกเครื่อง

### ลองเล่นบนเครื่องไหนก็ได้ (ไม่ต้องมี Windows)

โหมด `--simulate` ใช้แหล่งเหตุการณ์จำลองแทน Windows UI Automation — ทดสอบทั้งไปป์ไลน์ได้บน Linux/macOS:

```
pip install -e ".[dev]"
workforce-agent consent --grant
workforce-agent run --config config.example.yaml --simulate --duration-sec 10
workforce-agent view
```

ตรวจครบวงจร (mock ingest server + token auth + upload + viewer):

```
python tools/e2e_demo.py
```

ต้องผ่าน 12 checks (consent gate, simulate collect, upload, server-side verify, auth 200/401, viewer) แล้ว exit 0

### ฝั่ง Server (เฟส 2)

Ingest API + event store (SQLite สำหรับ pilot — เปลี่ยนเป็น PostgreSQL ได้ภายหลัง) และ Workflow Miner ที่สกัด events เป็น workflow drafts พร้อม human review:

```bash
# 1. เปิด ingest server (token จาก env — ห้ามใส่ใน CLI flag บน production)
export WORKFORCE_SERVER_TOKEN="$(openssl rand -hex 24)"
workforce-server serve --db events.db --port 8770

# 2. ฝั่งเครื่องผู้ใช้: ชี้ ingest_url ใน config.yaml แล้วอัปโหลด
workforce-agent upload --config config.yaml

# 3. สรุปข้อมูลในคลัง
workforce-server stats --db events.db

# 4. สกัด workflow drafts (heuristic — ไม่ต้องใช้ LLM)
workforce-miner mine --db events.db --registry registry/
workforce-miner list --registry registry/
workforce-miner show <id> --registry registry/

# 5. Human review — อนุมัติ/ปฏิเสธ พร้อมบันทึกผู้ตรวจ
workforce-miner approve <id> --registry registry/ --note "ตรงกับงานจริง"
workforce-miner reject <id> --registry registry/ --note "ลำดับผิด"
```

LLM enrichment (ใส่เพิ่มได้, optional) — ตั้ง env `WORKFORCE_LLM_BASE_URL`,
`WORKFORCE_LLM_API_KEY`, `WORKFORCE_LLM_MODEL` (OpenAI-compatible endpoint เช่น Qwen บน DGX Spark) แล้วเติม `--llm` ถ้า LLM ล่ม miner จะ fallback เป็น heuristic อัตโนมัติ — **เฉพาะ workflow ที่ approved เท่านั้นที่ส่งต่อเฟส 3 ได้**

ตรวจครบวงจรเฟส 2 (server จริง + agent simulate + upload + mine + approve):

```
python tools/e2e_phase2_demo.py
```

ต้องผ่าน 17 checks (รวม URL sanitize) แล้ว exit 0

### ฝั่ง Runner (เฟส 3)

Runner แปลง workflow ที่ approved แล้วเป็น execution plan — มี approval gate บังคับใช้ก่อนรันเสมอ:

```bash
# 1. สร้างแผนจาก workflow ที่ approve แล้วใน registry
workforce-runner plan <wf-id> --registry registry/

# 2. แผน low-risk รันได้ทันที (dry-run: จำลองทุก action ไม่แตะระบบจริง)
workforce-runner run <plan-id> --registry registry/

# 3. แผน high-risk (action มีคำเสี่ยง เช่น submit / pay / ส่ง / จ่าย / ลบ)
#    ถูกบล็อกจนกว่าคนจะอนุมัติ + บันทึกชื่อผู้อนุมัติ
workforce-runner approve <plan-id> --registry registry/ --by <ชื่อ> --note "ตรวจแล้ว"

# 4. ประวัติการรัน + สถิติ feedback ต่อ workflow (ป้อนกลับ miner)
workforce-runner history --registry registry/
workforce-runner feedback --registry registry/

# 5. Credential vault — รับค่าทาง stdin (ไม่หลุดเข้า shell history)
#    plan อ้างอิง credential ด้วยชื่อเท่านั้น — ค่าไม่ถูก log หรือ echo โดยเด็ดขาด
workforce-runner vault store erp_prod          # แล้วพิมพ์ค่าตามด้วย Enter
workforce-runner vault issue erp_prod --task task-001 --ttl 300
workforce-runner vault list
workforce-runner vault prune
```

กฎความปลอดภัยที่บังคับในโค้ด (ไม่ใช่แค่เอกสาร):

- workflow ที่ไม่ approved → plan และ run ปฏิเสธทันที (exit 2)
- high risk ต้องมี human approval record (ใคร/เมื่อไหร่/เหตุผล) — ไม่มีไม่รัน แม้แต่ dry-run
- executor มี 2 ตัว: `dry-run` (ค่าเริ่มต้น — จำลองอย่างเดียว ไม่แตะระบบจริง) และ `playwright` (browser จริงแบบ headless — ติดตั้งเพิ่ม: `pip install playwright && playwright install chromium`) — playwright ขับ browser ตัวแยก (isolated instance) ไม่แตะ desktop หรือ profile ของผู้ใช้, url allow-list เหลือ http/https/file เท่านั้น, url ที่มี username:password  встроенจะปฏิเสธ
- vault: ไฟล์ 0600, grant ผูกกับ task + TTL, หมดอายุแล้ว resolve ไม่ได้, ค่าไม่ถูก echo หรือ log
- `workforce-runner design <spec.json>` — สร้าง workflow ด้วยมือจาก action spec ที่มนุษย์เขียนเอง (click/type/fill/select/wait/extract + ชื่อ credential ใน vault) โดยไม่ต้องรอ observe — ทุก action ถูก validate ก่อนสร้าง draft
- video recording ของ executor เป็น opt-in (`--video-dir`) สำหรับเดโม/ดีบักบน browser instance แยกเท่านั้น — ห้ามเปิดบนเครื่องที่มีผู้ใช้จริง (PDPA)
- ทุก execution ลง runs.jsonl; คำสั่ง feedback สรุปจำนวนรัน/สำเร็จต่อ workflow

ตรวจครบวงจรเฟส 3 (mine → gate → approve → execute → vault → feedback):

```
python tools/e2e_phase3_demo.py
```

ต้องผ่าน 20 checks แล้ว exit 0

### ชั้น Verify + Routine Discovery (เฟส 3.5)

แนวคิดจาก 2 โปรเจกต์ภายนอกที่ implement เป็น native ในตัวระบบ (รายละเอียด + แหล่งอ้างอิง: [docs/integrations.md](docs/integrations.md)):

- OpenAdapt (MIT): action ใน design spec ใส่ `verify` ได้ (หลัง action สำเร็จต้องอ่านหลักฐานกลับจากหน้า — ไม่เจอ = ผล `unverified` และ run หยุดทันที) และ `success_marker` ได้ (กัน submit ซ้ำ — marker มีอยู่แล้ว click จะถูกข้ามเป็น `skipped-duplicate`) ทุกครั้งที่ playwright executor รัน จะเขียน receipt แบบ hash chain + ลายเซ็น Ed25519 ลง `receipts.jsonl` (ติดตั้งแพ็กเกจลายเซ็น: `pip install -e ".[receipts]"`)
- Robidium (Apache-2.0, University of Tartu): `workforce-miner routines` ค้น routine ที่ทำซ้ำจาก events ที่เก็บไว้ (ทนต่อ interruptions ระหว่างขั้นตอน + ให้คะแนน automatability + ตัดตัวซ้ำซ้อนออก) — ผลเป็นข้อเสนอเท่านั้น คนยังต้อง codify ผ่าน `workforce-runner design` และผ่าน approval gate ตามปกติ

```
workforce-miner routines --db events.db --min-support 3 --json routines.json
workforce-runner verify-chain --registry registry/    # ตรวจว่า audit chain ไม่ถูกแก้ไข
workforce-runner integrations                         # สถานะ integration ที่ติดตั้งอยู่
```

### การ build เป็น .exe (บน Windows)

PyInstaller cross-compile จาก Linux ไม่ได้ — ให้รันสคริปต์ build บนเครื่อง Windows ที่มี Python 3.10+:

```
packaging\build_exe.bat
```

ผลลัพธ์: `dist\workforce-agent.exe` — ไฟล์เดียว เครื่องเป้าหมายไม่ต้องติดตั้ง Python

## English

### What it does

A lightweight Windows daemon that samples the foreground window every N seconds
via the Windows UI Automation API and appends JSONL events locally. Built as
phase 1 of an observe → learn → automate pipeline for workflow mining.

### Why privacy-first

Employee activity monitoring is personal-data processing under Thailand's PDPA
(and GDPR-class rules elsewhere). This agent is designed around:

- explicit user consent, recorded and revocable
- data minimization: metadata only, no keystrokes, no screen recording
- credential-window exclusion enforced before anything touches disk
- configurable retention with automatic pruning

See [docs/privacy-pdpa.md](docs/privacy-pdpa.md) for the compliance checklist,
and [docs/usage.md](docs/usage.md) for the complete Thai usage guide (all
phases, CLI reference, exe build, troubleshooting).

### Install

```bash
pip install -e ".[windows]"   # Windows
workforce-agent consent --grant
cp config.example.yaml config.yaml
workforce-agent run --config config.yaml
workforce-agent view
```

The library modules (`privacy`, `buffer`, `config`, `consent`, `viewer`,
`upload`) are OS-independent and fully unit-tested — only the collector
requires Windows.

### Architecture

```
[Windows endpoint]
  collector (UIA) → privacy filter → local JSONL buffer → upload client
                                                            |
[server]  ingest API → event store → workflow miner (LLM)   |
              → registry + human review → orchestrator       |
              → approval gate → browser-use/Playwright runner
```

Details: [docs/architecture.md](docs/architecture.md)

### Roadmap

- [x] Phase 1 — Endpoint observer: consent, deny list, sensitive-window filter,
      JSONL buffer with dedupe + retention prune, local viewer, upload client
- [x] Phase 2 — Ingest server: bearer-token auth, server-side validation,
      SQLite event store (WAL) with per-machine stats — pilot-grade, zero deps
- [x] Phase 2 — Workflow Miner: session segmentation + step extraction into
      draft registry (JSON + Markdown) with approve/reject review CLI;
      optional LLM narrative via OpenAI-compatible endpoint (e.g. Qwen on
      DGX Spark) with graceful heuristic fallback
- [x] Phase 1.5 — Browser URL capture (Chrome/Edge): address bar via UIA with
      locale fallbacks; URLs sanitized before disk AND re-sanitized server-side
      (query/fragment/userinfo always stripped); enable with
      `capture_browser_url: true`. UIA capture validated on real Windows
      (Windows Server 2019 + Chrome, live desktop session) — address-bar
      readout + sanitize confirmed end-to-end; real-world pilot still pending
- [x] Phase 3 — Automation runner: plan → risk classification → human
      approval gate with audit trail → executor writing runs.jsonl +
      per-workflow feedback stats; credential vault with short-lived
      per-task grants (chmod 0600, values never logged)
- [x] Browser executor (Playwright) — isolated headless Chromium (never the
      user's desktop or profile), url allow-list (http/https/file), embedded
      credentials rejected, fail-fast with partial audit; optional dependency
      (`pip install playwright && playwright install chromium`); validated
      against a fake page in CI and a real headless browser on Windows
- [x] Click/type/fill/select actions in the browser executor — form/login flows
      via vault credential references (spec holds the NAME only; secret values
      never touch specs, plans, or logs); manual-design CLI
      (`workforce-runner design <spec.json>`) codifies human-authored action
      specs without waiting for observation; opt-in video recording for
      demo/debug of the isolated browser (off by default — PDPA)
- [x] Phase 3.5 — Verification layer (concepts adopted from OpenAdapt, MIT):
      post-action read-back (`verify` field on design-spec actions — an
      unverified write fails the run), duplicate-submit guard
      (`success_marker` on clicks), chain-signed run receipts (SHA-256 hash
      chain + optional Ed25519 via the `receipts` extra) and
      `workforce-runner verify-chain` tamper checks — proven against a real
      headless Chromium (verified pass, guarded skip, failed run)
- [x] Phase 3.5 — Robidium-style routine discovery (method from the
      University of Tartu tool, Apache-2.0, arXiv:2106.13446): frequent
      app-sequence mining with gap tolerance, automatability scoring and
      non-redundant aggregation → `workforce-miner routines` (candidates
      only — humans still design and approve)
- [x] Phase 2 production store (events) — PostgreSQL backend via pg8000
      (pure-Python, CPython 3.14-ready): `store.py` exposes SqliteStore +
      PostgresStore behind one interface; run with
      `workforce-server serve --backend postgres --pg-config <json>`. The
      `machines` upsert is qualified for PostgreSQL; the secret lives in a
      server-side JSON config (never in code, CLI args, or logs). Validated
      end-to-end on Windows Server 2019 + PostgreSQL 17 (HTTP /ingest →
      PostgreSQL → /stats + independent SQL cross-check); the SQLite path and
      all existing callers (miner, tests, tools) are unchanged.
- [ ] Phase 2 production store (screenshots) — MinIO object store for
      keyframe screenshots from browser-automation runs

### Try it without Windows (demo)

The `--simulate` mode swaps the Windows UIA collector for a mock event source, so the whole pipeline runs on Linux/macOS:

```bash
pip install -e ".[dev]"
workforce-agent consent --grant
workforce-agent run --config config.example.yaml --simulate --duration-sec 10
workforce-agent view
```

Full end-to-end checks:

```bash
python tools/e2e_demo.py         # phase 1: 12 checks, exit 0 = all passed
python tools/e2e_phase2_demo.py  # phase 2: 17 checks (server + agent + mine + review + url sanitize)
```

### Server side (phase 2)

```bash
export WORKFORCE_SERVER_TOKEN="$(openssl rand -hex 24)"
workforce-server serve --db events.db --port 8770   # bearer-token ingest API
workforce-server stats --db events.db

workforce-miner mine --db events.db --registry registry/
workforce-miner list|show|approve|reject <id> --registry registry/
```

Mining is deterministic (session segmentation + step extraction). With
`WORKFORCE_LLM_BASE_URL` / `WORKFORCE_LLM_API_KEY` / `WORKFORCE_LLM_MODEL`
set, `mine --llm` adds a Thai narrative per draft via any OpenAI-compatible
endpoint; if the LLM is down the heuristic draft is kept. Only `approved`
workflows may feed the phase-3 runner.

### Runner side (phase 3 — skeleton)

```bash
workforce-runner plan <wf-id> --registry registry/     # refuses unapproved workflows
workforce-runner run <plan-id> --registry registry/    # executor: dry-run (default) or playwright
workforce-runner approve|reject <plan-id> --by <name>  # human gate, audit trail
workforce-runner history|feedback --registry registry/
workforce-runner vault store|list|issue|prune          # stdin input, chmod 0600
```

Safety rules enforced in code: high-risk plans (submit/pay/send/delete/purchase/confirm — Thai keywords included) are blocked until a human approval record exists; the default executor is `dry-run` (simulates actions, writes `runs.jsonl`); the `playwright` executor drives an isolated headless Chromium with a url allow-list (http/https/file only), rejects urls with embedded credentials, fails fast and keeps a partial audit trail; unknown executors (e.g. `browser-use`) raise NotAvailableError; credential vault grants are per-task with TTL and secrets are never logged or echoed.

```bash
python tools/e2e_phase3_demo.py   # phase 3: 20 checks, exit 0 = all passed
```

### Building the Windows .exe

PyInstaller cannot cross-compile from Linux — run the build script on a Windows machine with Python 3.10+:

```bat
packaging\build_exe.bat
```

Output: `dist\workforce-agent.exe` — single file, runs on the target machine without Python installed.

### Development

```bash
pip install -e ".[dev]"
pytest -q
```

### License

MIT — see [LICENSE](LICENSE)