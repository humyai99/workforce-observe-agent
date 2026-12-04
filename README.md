# workforce-observe-agent

Privacy-first endpoint observation agent — เฟสแรกของแพลตฟอร์ม
**observe → learn → automate** สำหรับแปลงงานที่ทำซ้ำของพนักงานเป็น workflow
ที่ AI รันแทนได้ในอนาคต

โปรแกรมนี้รันบนเครื่องผู้ใช้ (Windows) และเก็บเฉพาะ **metadata** การใช้งาน:
app ไหนเปิดอยู่, หน้าต่างอะไร, สถานะ idle — เพื่อวิเคราะห์ว่าคนทำงานอะไรซ้ำๆ
และควร automatize ส่วนไหน **ไม่เก็บ keystroke, ไม่ record จอ, ไม่แตะ password**

> สถานะ: MVP (เฟส 1) — ตัวเก็บข้อมูล + viewer + upload client
> เฟสนำ go: Workflow Miner (LLM) และ Automation Runner ดูใน [Roadmap](#roadmap)

---

## ภาษาไทย

### สิ่งที่จะเก็บ / ไม่เก็บ

| เก็บ | ไม่เก็บ |
|---|---|
| ชื่อ app ที่ foreground | keystroke / keyboard buffer |
| ชื่อหน้าต่าง (window title) | password / OTP / fields ที่อ่อนไหว (drop อัตโนมัติ) |
| สถานะ idle (ไม่มี input > N นาที) | clipboard |
| URL browser (แผน phase ถัดไป) | เสียง, screen recording |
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
- **Sensitive window filter** — หน้าต่างที่มีคำว่า password/otp/rหัสผ่าน/บัตรเครดิต
  จะถูก drop ก่อนเขียนลง disk เสมอ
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

See [docs/privacy-pdpa.md](docs/privacy-pdpa.md) for the compliance checklist.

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
- [ ] Phase 1.5 — Browser URL capture (Chrome/Edge via UIA or extension)
- [ ] Phase 2 — Ingest API + PostgreSQL event store + MinIO (screenshots)
- [ ] Phase 2 — Workflow Miner: LLM (local, e.g. Qwen on DGX Spark) turns
      events into step-by-step workflow drafts; human review UI
- [ ] Phase 3 — Automation runner: browser-use / Playwright in a sandboxed VM,
      credential vault, human approval gate for risky actions

### Try it without Windows (demo)

The `--simulate` mode swaps the Windows UIA collector for a mock event source, so the whole pipeline runs on Linux/macOS:

```bash
pip install -e ".[dev]"
workforce-agent consent --grant
workforce-agent run --config config.example.yaml --simulate --duration-sec 10
workforce-agent view
```

Full end-to-end check (mock ingest server + token auth + upload + viewer):

```bash
python tools/e2e_demo.py   # 12 checks, exit 0 = all passed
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