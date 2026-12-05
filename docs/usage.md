# คู่มือวิธีใช้ (Usage Guide)

ระบบ observe → learn → automate สำหรับพนักงาน (Siphya Group)
เวอร์ชันเอกสาร: 2026-12-05 | สถานะ: ครบทุกเฟส (MVP + browser executor + video recording + manual design)

---

## 1. ภาพรวมระบบ

| เฟส | ชื่อ | เครื่องมือ | หน้าที่ |
|---|---|---|---|
| 1 | Observe | `workforce-agent` | เก็บ metadata การใช้งานบนเครื่องผู้ใช้ (app, window title, idle, URL) — privacy-first |
| 2 | Learn | `workforce-server` + `workforce-miner` | รับ event เข้า ingest API (SQLite) แล้วสกัดเป็น workflow draft ให้คนรีวิว |
| 3 | Automate | `workforce-runner` | แปลง workflow ที่ approved เป็น execution plan → risk gate →_human approve → รันจริง (dry-run หรือ playwright) |

กฎเหล็กที่ทุกเฟสต้อง respect:

- ต้องมี consent จากผู้ใช้ก่อน `run` เสมอ (ไม่มี consent = exit 1)
- เก็บเฉพาะ metadata — ห้าม keystroke, password field, clipboard, เสียง, screen recording
- Privacy filter ทำงานก่อนข้อมูลออกจากเครื่อง (deny list + drop หน้าต่าง sensitive)
- Retention 30 วัน (`prune` ลบไฟล์หมดอายุ)
- เฉพาะ workflow ที่มนุษย์ `approve` แล้วเท่านั้นที่ automate ได้
- เฉพาะ plan ที่ risk ต่ำจึงรันได้ทันที; risk สูงต้อง `approve` ผ่านมนุษย์ก่อน
- ค่า secret ใน vault ไม่ถูกเขียนลง audit log EVER (log แค่ชื่อ)

---

## 2. การติดตั้ง

### 2.1 จาก source (Python 3.10+)

Windows (เครื่อง agent):

```bat
pip install -e ".[windows]"
```

Linux/macOS (เครื่อง server — ไม่ต้องมี dependency หนัก):

```bash
pip install -e .
```

เพิ่ม browser executor (เฟส 3 แบบรัน browser จริง):

```bash
pip install -e ".[browser]"
playwright install chromium
```

### 2.2 ตัวสั่งการที่มีหลังติดตั้ง

| คำสั่ง | หน้าที่ |
|---|---|
| `workforce-agent` | agent ฝั่งผู้ใช้ (run/view/consent/prune/upload) |
| `workforce-server` | ingest API + event store (serve/stats) |
| `workforce-miner` | สกัด workflow draft (mine/routines/list/show/approve/reject) |
| `workforce-runner` | automation runner (design/plan/approve/reject/run/list/history/feedback/vault/verify-chain/integrations) |

---

## 3. เฟส 1 — Agent (Observe)

### 3.1 ให้ consent ก่อน (บังคับครั้งเดียวต่อเครื่อง)

```bat
workforce-agent consent --grant
```

ตรวจสอบสถานะ / ยกเลิก:

```bat
workforce-agent consent
workforce-agent consent --revoke
```

### 3.2 รัน agent

โหมดจริง (Windows เท่านั้น — ใช้ UI Automation จับหน้าต่าง):

```bat
workforce-agent run --config config.yaml
```

โหมด simulate (ทดสอบทุก OS ไม่แตะ UI จริง):

```bat
workforce-agent run --simulate --duration-sec 60
```

### 3.3 ดูผล / ดูแลไฟล์

```bat
workforce-agent view          :: สรุป events + top apps + top URLs
workforce-agent prune         :: ลบไฟล์ event ที่เกิน retention (30 วัน)
workforce-agent upload        :: อัปโหลดไฟล์ event ไป ingest API
```

ไฟล์ทั้งหมดอยู่ใน home directory ของ agent (ค่าเริ่มต้น `~/.workforce-agent` หรือ
env `WORKFORCE_AGENT_HOME`): `events_*.jsonl`, `consent.json`, `config.yaml`

### 3.4 config.yaml

คัดลอก `config.example.yaml` มาเป็น `config.yaml` แล้วแก้:

- `machine_id` — ชื่อเครื่อง/รหัสพนักงาน (ใส่จริงตอน deploy)
- `server_url` + `server_token` — ของ ingest API (เฟส 2)
- `capture_browser_url` — เปิด/ปิดการจับ URL browser (เฟส 1.5, ค่าเริ่มต้น `false`)
- `collect_interval_sec` — ช่วงเวลาสุ่มตัวอย่าง

หมายเหตุ: ไฟล์ config ต้องเป็น UTF-8 ไม่มี BOM (PowerShell `Set-Content -Encoding utf8` ใส่ BOM ทำให้ parse ไม่ได้ — ใช้ `[System.IO.File]::WriteAllText` แทน)

---

## 4. เฟส 1.5 — Browser URL capture

- เปิด `capture_browser_url: true` ใน config
- agent จะอ่าน address bar ของ Chrome/Edge ผ่าน UIA ทุกรอบเก็บตัวอย่าง
- sanitize 3 ชั้น: agent ตัด query ที่ดู sensitive ก่อนลง disk → drop path ที่ sensitive ทั้งหมด → server re-sanitize อีกชั้น
- URL ที่ผ่าน filter จะโผล่ในคอลัมน์ `url` ของ event และใน `view` (top URLs)

---

## 5. เฟส 2 — Server + Miner (Learn)

### 5.1 เปิด ingest API (เครื่อง server)

```bash
ตั้ง env `WORKFORCE_SERVER_TOKEN` ให้เป็น token เดียวกับที่ฝั่ง agent ใช้ (สร้างค่าใหม่ตอน runtime ด้วย secrets.token_urlsafe())
workforce-server serve --host 0.0.0.0 --port 8090 --db events.db
workforce-server stats --db events.db
```

- endpoint: `POST /ingest` (bearer token), `GET /health`, `GET /stats`

ฝั่ง agent ชี้ `server_url` + `server_token` ใน config แล้วรัน `workforce-agent upload`

### 5.2 สกัด workflow draft

```bash
workforce-miner mine --db events.db --registry drafts/
workforce-miner list --registry drafts/
workforce-miner show <wf-id> --registry drafts/
workforce-miner approve <wf-id> --registry drafts/ --reviewer <ชื่อ>
workforce-miner reject  <wf-id> --registry drafts/ --reviewer <ชื่อ> --note <เหตุผล>
workforce-miner routines --db events.db --min-support 3 --json routines.json
```

- แต่ละ draft มีไฟล์ JSON + Markdown ใน `drafts/` ให้มนุษย์อ่านก่อนตัดสินใจ
- เฉพาะ `approved` ที่ส่งต่อเฟส 3 ได้
- เลือกใช้ LLM narrative ได้ผ่าน env (ค่าเริ่มต้น: heuristic deterministic — LLM ล่มต้อง fallback เสมอ)
- `routines` (Robidium-style) ค้น routine ที่ทำซ้ำข้าม sessions: n-grams ของ app + ทนต่อ interruptions + คะแนน automatability + ตัดตัวซ้ำซ้อน — ผลเป็นข้อเสนอเท่านั้น คนต้องเลือกแล้ว codify ผ่าน `workforce-runner design` เอง (ดู 6.4)

---

## 6. เฟส 3 — Runner (Automate)

### 6.1 Credential Vault (เก็บค่า secret แยกต่างหาก ไม่อยู่ใน config)

```bat
workforce-runner vault store <ชื่อ>          :: วางค่า secret ทาง stdin (ไม่ผ่าน argument — ไม่ติด shell history)
workforce-runner vault list                   :: แสดงเฉพาะชื่อ ไม่แสดงค่า
workforce-runner vault issue <ชื่อ> --task <task-id> --ttl 300
workforce-runner vault prune
```

- ไฟล์ vault chmod 0600; grant ผูกกับ task id + หมดอายุตาม TTL (ค่าเริ่มต้น 300 วินาที)
- executor ขอค่าจาก grant ตอนรันจริงเท่านั้น — ค่าไม่ถูก log ไม่ว่ากรณีใด

### 6.2 Design workflow ด้วยมือ (ไม่ต้องรอ observe)

เขียน spec JSON เช่น `my_flow.json`:

```json
{
  "machine_id": "PC-ACCOUNT-01",
  "note": "กรอกใบ APV จาก template",
  "actions": [
    {"kind": "navigate", "url": "https://mango.spy.co.th/AP"},
    {"kind": "click", "selector": "#btn-new"},
    {"kind": "fill", "selector": "#amount", "text": "45000"},
    {"kind": "fill", "selector": "#password", "credential": "erp_user"},
    {"kind": "select", "selector": "#company", "value": "siphya"},
    {"kind": "wait", "seconds": 2},
    {"kind": "extract", "target": "#result"}
  ]
}
```

แล้ว:

```bat
workforce-runner design my_flow.json --registry drafts\
```

ทุก action ถูก validate ก่อนสร้าง draft (kind ไม่รู้จัก / URL scheme ไม่อนุญาต / selector ไม่ครบ / wait เกิน 60s / credential ไม่เป็นชื่อ vault = ปฏิเสธทันที rc=2)

ตาราง action ที่รองรับ:

| kind | ฟิลด์บังคับ | ฟิลด์เสริม | หมายเหตุ |
|---|---|---|---|
| `launch` | — | `app` | เปิด browser instance แยก (isolated) |
| `navigate` | `url` | — | allow-list: http/https/file เท่านั้น (ปฏิเสธ javascript:, user:pass@host) |
| `click` | `selector` | `timeout_ms`, `verify`, `success_marker` | กด element — ดูหัวข้อ 6.4 |
| `type` | `selector` + (`text` หรือ `credential`) | `timeout_ms`, `verify` | `credential` = ชื่อใน vault (ค่า secret ไม่อยู่ใน spec) |
| `fill` | `selector` + (`text` หรือ `credential`) | `timeout_ms`, `verify` | คล้าย type แต่ clear ค่าเดิมก่อน |
| `select` | `selector` + `value` | `timeout_ms`, `verify` | เลือก option |
| `wait` | `seconds` (0–60) | `marker` | หน่วงเวลาตายตัว; ถ้ามี `marker` จะ poll หาจนเจอ (CSS selector หรือข้อความ) ก่อนทำต่อ — หมดเวลา = run ล้มเหลว เหมาะกับรอ SPA หนักๆ render จริง |
| `extract` | — | `target` | บันทึก title + url ของหน้าปัจจุบันลง audit |
| `evaluate` | `js` | `out` | รัน JS ในหน้าเว็บ (expression หรือ function string — function ถูกห่อเป็น IIFE อัตโนมัติ) ผลลัพธ์ JSON บันทึกลง data\<out> ใน registry และ audit เก็บเฉพาะขนาดไฟล์/จำนวนแถว ไม่เก็บเนื้อหาข้อมูล — ทุกกรณีจัดเป็น high risk ต้องผ่าน human approval |

### 6.3 Plan → gate → run

```bat
workforce-runner plan <wf-id> --registry drafts\     :: สร้าง plan + จัดชั้น risk
workforce-runner list --registry plans\               :: ดู plans + risk
workforce-runner approve <plan-id> --by <ชื่อ>        :: มนุษย์อนุมัติ (จำเป็นเมื่อ risk สูง)
workforce-runner reject  <plan-id> --by <ชื่อ> --note <เหตุผล>
workforce-runner run <plan-id> --executor dry-run              :: จำลอง (ปลอดภัยสุด)
workforce-runner run <plan-id> --executor playwright           :: รัน browser จริง
workforce-runner run <plan-id> --executor playwright --video-dir C:\wfa-videos   :: ถอดวิดีโอ (opt-in)
workforce-runner history --registry plans\            :: run ล่าสุด
workforce-runner feedback --registry drafts\          :: สถิติต่อ workflow (completed/failed)
```

- risk สูงเมื่อ: มี action ที่ค่า `credential` (vault reference) หรือเจอ keyword เสี่ยง (submit/pay/send/delete/purchase/confirm/จ่าย/ส่ง/ลบ/สั่งซื้อ/ยืนยัน/อนุมัติ/โอน/เผยแพร่ ฯลฯ) — เจตนาให้ flag เกินดีกว่าขาด
- ไม่ approve = run ปฏิเสธ (rc=2)
- fail-fast: action ไหน error หยุดทันที ไม่รันต่อ; audit record ของทุก action (รวมที่ error) ถูกเขียนลง `runs.jsonl`
- video recording เป็น opt-in สำหรับเดโม/ดีบักบน browser instance แยกเท่านั้น — ห้ามเปิดบนเครื่องที่มีผู้ใช้จริงหรือ workflow จริง (PDPA)

---

### 6.4 Verification layer + Routine discovery (เฟส 3.5)

แนวคิดจาก OpenAdapt (MIT) และ Robidium (Apache-2.0, University of Tartu) ที่ implement เป็น native ในตัวระบบ — ไม่มี runtime dependency หนัก (รายละเอียด + แหล่งอ้างอิง: [integrations.md](integrations.md)):

```bat
workforce-runner verify-chain --registry drafts/    :: ตรวจว่า audit receipts ไม่ถูกแก้ไข
workforce-runner integrations                       :: สถานะ integration (playwright/cryptography/openadapt)
```

- ฟิลด์ `verify` (ตัวเลือก) ใน action เช่น `{"selector": "#result"}` หรือ `{"text": "ยืนยันสำเร็จ"}` — หลัง action สำเร็จระบบอ่านหลักฐานกลับจากหน้า; ไม่เจอ = ผล `unverified` และ run หยุดทันที (stop instead of guessing)
- ฟิลด์ `success_marker` (เฉพาะ click) เช่น `"#result"` — ถ้า marker มีอยู่แล้ว (งานเขียนเกิดขึ้นแล้ว) click จะถูกข้ามเป็น `skipped-duplicate` แทนการกดซ้ำ — กัน submit ซ้ำจริง (สำคัญกับ flow APV/PO)
- ทุก playwright run เขียน receipt ลง `receipts.jsonl` แบบ hash chain (SHA-256) + ลายเซ็น Ed25519 เมื่อติดตั้ง `pip install -e ".[receipts]"` — receipt มีเฉพาะ sanitized audit records (ไม่มีการเขียนค่า secret ลงใน receipt) และไฟล์กุญแจถูกตั้งสิทธิ์ 0600
- คำสั่ง `verify-chain` ตรวจจับการแก้ไข/ตัดทอนไฟล์ receipts ได้ (คืน rc=2 เมื่อ chain broken)
- `workforce-miner routines` คือด้าน discover: คนเป็นผู้ดูรายชื่อผู้เสนอแล้วเลือก codify ผ่าน `design` — ไม่มีอะไรถูก automate อัตโนมัติ

---

## 7. การ build เป็น .exe (ทำบน Windows x64)

PyInstaller cross-compile จาก Linux → Windows ไม่ได้ จึงต้อง build บนเครื่อง Windows:

```bat
cd \work\workforce-agent
packaging\build_exe.bat
```

ผลลัพธ์: `dist\workforce-agent.exe` (onefile, console)

ทดสอบ exe:

```bat
dist\workforce-agent.exe consent --grant
dist\workforce-agent.exe run --simulate --duration-sec 10
dist\workforce-agent.exe view
```

หมายเหตุ:

- exe ครอบคลุม command ของ `workforce-agent` เท่านั้น; `workforce-server` / `workforce-miner` / `workforce-runner` ยังต้องรันผ่าน Python (หรือ build เพิ่มด้วย batch เดียวกันโดยเปลี่ยน entry point)
- build machine ต้องมี Python 3.10+ ใน PATH (bat จะสร้าง venv `.venv-build` ให้เอง)
- ถ้าต้องการ playwright ใน exe ต้อง bundle browser runtime เพิ่ม — แนะนำรัน runner ผ่าน Python บนเครื่องที่จะ automate

---

## 8. Troubleshooting

| อาการ | สาเหตุ | วิธีแก้ |
|---|---|---|
| `workforce-agent run` exit 1 ทันที | ยังไม่มี consent | `workforce-agent consent --grant` |
| `yaml.reader.ReaderError: unacceptable character #x0084` | config.yaml มี BOM (PowerShell ใส่ให้) | เขียนใหม่เป็น UTF-8 no BOM ด้วย `[System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))` |
| `NO CAPTURE` เมื่อรัน UI ผ่าน SSH | SSH session ไม่มี desktop | รันผ่าน Scheduled Task `-LogonType Interactive` หรือ RDP console |
| print ภาษาไทยเพี้ยนผ่าน SSH console | codepage ของ console | `set PYTHONIOENCODING=utf-8` ก่อนรัน |
| `NotAvailableError` เมื่อ run playwright | ยังไม่ติดตั้ง playwright | `pip install -e ".[browser]"` แล้ว `playwright install chromium` |
| `url scheme not allowed` | URL อยู่ใน allow-list ไม่ผ่าน | ใช้ http/https/file เท่านั้น |
| event หายไปทั้งที่รัน agent | PrivacyFilter drop (title มีคำว่า password/token ฯลฯ) | by design — ถ้า=title จริงของงานให้ปรับ deny list ใน privacy.py พร้อมบันทึกเหตุผล |
| vault `issue` fail: grant expired | TTL หมดก่อนรัน | issue ใหม่ก่อน run หรือเพิ่ม `--ttl` |

---

## 9. ตัวอย่างครบวงจร (end-to-end)

```bat
:: --- เครื่องผู้ใช้ (Windows) ---
workforce-agent consent --grant
workforce-agent run --config config.yaml --duration-sec 3600
workforce-agent upload

:: --- เครื่อง server ---
workforce-server serve --port 8090 --db events.db
workforce-miner mine --db events.db --registry drafts\
workforce-miner list --registry drafts\
workforce-miner approve <wf-id> --registry drafts\ --reviewer kunt-it

:: --- เครื่องที่จะ automate ---
workforce-runner plan <wf-id> --registry drafts\
workforce-runner run <plan-id> --executor dry-run     :: ทดสอบก่อนเสมอ
workforce-runner approve <plan-id> --by kunt-it       :: ถ้า risk สูง
workforce-runner run <plan-id> --executor playwright
workforce-runner feedback --registry drafts\
```

---

## 10. เอกสารเสริม

- `README.md` — ภาพรวม + quick start (TH/EN)
- `docs/architecture.md` — สถาปัตยกรรม + การพิสูจน์บน Windows จริง
- `docs/privacy-pdpa.md` — นโยบาย privacy และ PDPA
- `config.example.yaml` — ตัวอย่าง config