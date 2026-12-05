# การเชื่อมต่อกับเครื่องมือภายนอก: OpenAdapt + Robidium

เอกสารนี้อธิบายว่าเรานำแนวคิดจากโปรเจกต์ภายนอก 2 ตัวมาใช้อย่างไร ในระบบ
workforce-observe-agent ทั้ง 2 ตัวไม่ได้ถูกติดตั้งเป็น runtime dependency ของ
แกนหลัก — แนวคิดถูก implemented ใหม่เป็น Python ล้วน (stdlib) ในตัวระบบเอง
จึงรันได้ทุกเวอร์ชันที่รองรับ และไม่มี dependency หนักเข้ามาในเครื่องผู้ใช้

## 1. OpenAdapt — ชั้น verify/execution (MIT License)

แหล่งอ้างอิง: github.com/OpenAdaptAI/OpenAdapt (MIT), แพ็กเกจ PyPI
`openadapt` / `openadapt-flow` / `openadapt-verify` (full stack ต้องใช้
Python 3.11–3.12 เท่านั้น — upstream pin ไว้ที่ <3.13)

OpenAdapt คือ "verified execution layer" สำหรับ computer-use agents:
compile GUI workflow เป็นโปรแกรม deterministic, อ่านผลลัพธ์กลับจาก
system of record แทนการสมมติว่า "ไม่มี exception = สำเร็จ", และออก
ลายเซ็น Ed25519 ต่อทุกการเขียน (receipt)

### สิ่งที่เรานำมา (implemented ใน `src/workforce_agent/verified.py`)

1. Commit-boundary read-back — action ใน design spec ใส่ฟิลด์ `verify` ได้:
   หลัง action สำเร็จ ระบบต้องเจอหลักฐานบนหน้า (selector หรือ text)
   จึงจะถือว่า "ok" — ถ้าไม่เจอ ผลจะเป็น `unverified` และ run หยุดทันที
   (stop instead of guessing) ไม่เดินต่อ
2. Duplicate-submit guard — action `click` ใส่ฟิลด์ `success_marker` ได้:
   ถ้า marker มีอยู่แล้ว (งานเขียนเกิดขึ้นแล้ว) click จะถูกข้ามเป็น
   `skipped-duplicate` แทนการกดซ้ำ — ป้องกันการ submit ซ้ำจริง ๆ
   (สำคัญมากกับ flow ประเภท APV/PO)
3. Signed receipts — ทุกครั้งที่ playwright executor รัน job จะเขียน
   receipt ต่อ 1 รายการลงใน `receipts.jsonl` ข้าง ๆ `runs.jsonl`
   แบบ hash chain (SHA-256) และเซ็น Ed25519 เมื่อติดตั้ง `cryptography`
   (extra: `pip install -e ".[receipts]"`) — ไม่สามารถแก้ไขย้อนหลังได้อย่างเงียบ ๆ
   ตรวจด้วย `workforce-runner verify-chain --registry ...`

คำศัพท์วิธีตรวจสอบ (evidence methods) ใช้ชุดเดียวกับ OpenAdapt:
`same_screen`, `reopened`, `separate_session`, `system_of_record`,
`caller_check` — ระบุใน `verify.evidence` ได้ (ค่าเริ่มต้น `same_screen`)

### ตัวอย่าง design spec ที่มี verification

```json
{
  "machine_id": "PC-01",
  "note": "ส่งแบบฟอร์มและยืนยันผลลัพธ์",
  "actions": [
    {"kind": "launch", "app": "chrome.exe"},
    {"kind": "navigate", "url": "https://internal.example/form"},
    {"kind": "click", "selector": "#submit",
     "verify": {"selector": "#result", "evidence": "same_screen"},
     "success_marker": "#result"},
    {"kind": "extract"}
  ]
}
```

หมายเหตุ: `success_marker` ใช้กับ `click` เท่านั้น (ใส่กับ kind อื่น — system จะปฏิเสธตอน design) และ `verify` อ่านค่ากลับจากหน้าปัจจุบันเท่านั้น —
ถ้าต้องการตรวจเชิงลึกกว่านั้น (เปิด record กลับดู, เช็ก DB) ให้เขียนเป็น
action `navigate`/`extract` ถัดไปพร้อม `verify` ของตัวเอง

### ถ้าอยากใช้ openadapt ตัวจริง

รัน `workforce-runner integrations` เพื่อดูสถานะ: ถ้า Python เป็น 3.11/3.12
และติดตั้งแพ็กเกจแล้ว ระบบจะรายงานว่าใช้ได้ — ใช้คู่กับชั้น native ของเราได้
(เช่น record/compile/replay เวอร์ชันของเขาในเครื่อง dev) ส่วน Python
≥3.13 (เช่นเครื่องทดสอบปัจจุบัน) ติดตั้งไม่ได้ตาม pin ของ upstream —
ชั้น `verified.py` ของเราครอบคลุมแนวคิดหลักอยู่แล้ว

## 2. Robidium — วิธี discover routine จาก logs (Apache-2.0)

แหล่งอ้างอิง: github.com/volodymyrLeno/Robidium (University of Tartu,
Apache-2.0), Leno et al., "Discovering Executable Routine Specifications
from User Interaction Logs" (arXiv:2106.13446)

Robidium คือเครื่องมือวิจัยที่ค้น "routine" (ขั้นตอนงานที่ทำซ้ำ ๆ) จาก UI logs
ที่ยาวระดับวันทำงาน: segment → หา sequence ที่เกิดซ้ำ → ประเมินว่า
automate ได้มั้ย → รวมผลเป็นชุด candidate ที่ไม่ซ้ำซ้อน → compile เป็น
RPA script

### สิ่งที่เรานำมา (implemented ใน `src/workforce_agent/miner.py`)

ฟังก์ชัน `discover_routines()` + คำสั่ง `workforce-miner routines`:

1. แต่ละ session กลายเป็นลำดับ app tokens (จาก events ที่เก็บเฉพาะ metadata)
2. candidates = n-grams ของ app ที่พบใน ≥ min_support sessions
   (นับทั้งแบบติดกันและแบบมี interruptions — gap tolerance)
3. คะแนน automatability = 0.5×support ratio + 0.3×length ratio +
   0.2×match stability (exact vs gap-tolerant)
4. aggregation: ตัด candidate ที่ปรากฏอยู่ภายใน candidate ที่แรงกว่าออก
   → ได้ลำดับความสำคัญที่ไม่ซ้ำซ้อน

ผลลัพธ์เป็น "ข้อเสนอ" เท่านั้น — คนต้องเลือกเอง แล้ว codify ผ่าน
`workforce-runner design` และผ่าน approval gate ตามปกติ ไม่มีอะไร
ถูก automate อัตโนมัติจากผลลัพธ์นี้

### ใช้จริง

```
workforce-miner routines --db events.db --min-support 3 --json routines.json
```

ตัวอย่างผลลัพธ์จากเดโม (4 sessions, routine 5 ขั้นตอน):

```
RANK  SCORE  SUP  LEN  STAB  MACHINE     PATTERN
1     88.8   4    5    1.0   PC-SMOKE    excel.exe -> chrome.exe -> outlook.exe -> chrome.exe -> excel.exe
```

## 3. ความปลอดภัย / PDPA

- receipts เก็บเฉพาะ sanitized audit records ที่ executor เขียนอยู่แล้ว
  (kind, selector, ชื่อ credential จาก vault — ไม่เคยมีค่า secret)
- กุญแจ Ed25519 ถูกสร้างครั้งเดียวข้าง receipts.jsonl และ chmod 0600
- `verify-chain` ตรวจจับการแก้ไข/ตัดทอน file ได้ (hash chain + ลายเซ็น)
- routine discovery ทำงานบน metadata เท่านั้น — ไม่มีการอัดจอหรือบันทึก keystroke เพิ่มจากของเดิม

## 4. ผลการตรวจสอบ (live demo, Linux, headless Chromium จริง)

- run ที่ click #submit พร้อม `verify: #result` → ผล `ok` +
  `verify.observed: True` (method same_screen)
- click #submit ครั้งที่สองพร้อม `success_marker: #result` →
  `skipped-duplicate` (กดจริง 1 ครั้งเท่านั้น)
- run ที่ click element ที่ไม่มีอยู่ → error → status `failed` (fail-fast)
- receipts: 2 รายการ, signed 2/2, `verify-chain` → OK
- เทสต์ทั้งหมด: pytest 130 ผ่าน, e2e 12/12 + 17/17 + 20/20