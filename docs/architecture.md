# Architecture — observe → learn → automate

```mermaid
flowchart TB
    subgraph EP["Phase 1 — Endpoint (Windows)"]
        C["Collector<br/>UI Automation events"] --> F["Privacy Filter<br/>deny list + sensitive window drop"]
        F --> B["Local JSONL Buffer<br/>dedupe + retention prune"]
        B --> U["Upload Client<br/>mTLS/bearer, retry"]
    end

    subgraph SRV["Phase 2 — Server (on-prem)"]
        U --> API["Ingest API"]
        API --> MQ["Message Queue"]
        MQ --> ES[("Event Store<br/>PostgreSQL")]
        MQ --> OBJ[("Screenshot Store<br/>MinIO (future)")]
        ES --> M["Workflow Miner (LLM)<br/>local model — data stays on-prem"]
        M --> REG["Workflow Registry<br/>versioned templates"]
        REG --> RV["Human Review UI"]
    end

    subgraph AUT["Phase 3 — Automation"]
        RV --> O["Orchestrator<br/>task queue + scheduler"]
        O --> G{"Approval Gate<br/>risky action?"}
        G -->|approved| R["Execution Runner<br/>dry-run | Playwright headless (isolated)"]
        V["Credential Vault<br/>per-task short-lived creds"] --> R
        R --> T["Target systems<br/>(ERP, internal web, SaaS)"]
    end

    R -.->|execution logs / failures| M
```

## สถานะการ implement

| ส่วน | สถานะ | ไฟล์ |
|---|---|---|
| Endpoint agent (consent, filter, buffer, upload) | ✅ เฟส 1 | `src/workforce_agent/{cli,consent,privacy,buffer,collector,upload,viewer}.py` |
| Ingest API + event store | ✅ เฟส 2 (pilot) | `src/workforce_agent/server.py` — stdlib ThreadingHTTPServer + SQLite (WAL), bearer token, server-side validation; production path = PostgreSQL + MinIO |
| Workflow Miner | ✅ เฟส 2 | `src/workforce_agent/miner.py` — session segmentation (gap 15 นาที) + step extraction → draft registry (JSON + Markdown) + `mine/list/show/approve/reject` CLI; LLM narrative เสริมผ่าน OpenAI-compatible endpoint (env config) พร้อม fallback heuristic |
| Human review | ✅ ผ่าน CLI | `workforce-miner approve/reject <id>` — บันทึก reviewer + note + timestamp; เฉพาะ `approved` ที่ส่งต่อเฟส 3 ได้ |
| Browser URL capture | ✅ เฟส 1.5 (พิสูจน์บน Windows จริงแล้ว) | `src/workforce_agent/url_capture.py` — UIA locator chain (Edge AutomationId + Chrome EN/TH name), sanitize ก่อนลง disk + ซ้ำฝั่ง server, เปิดด้วย `capture_browser_url: true`; พิสูจน์บน Windows Server 2019 + Chrome (desktop จริง): อ่าน address bar + sanitize ผ่าน, collector จับ event จริงได้ (app=chrome.exe + url) |
| Automation runner | ✅ เฟส 3 | `src/workforce_agent/runner.py` — plan → risk classification (EN+TH keywords) → human approval gate (audit trail) → executor + runs.jsonl + feedback; `src/workforce_agent/browser_executor.py` — Playwright executor (headless Chromium แยก instance, url allow-list http/https/file, ปฏิเสธ url ที่มี credential, fail-fast + partial audit, optional dependency); `src/workforce_agent/vault.py` — credential grants per-task + TTL (chmod 0600, never logged) |

## หลักการออกแบบ

1. **Filter ก่อนส่งออกเสมอ** — privacy filter ทำงานบน endpoint ก่อนข้อมูล
   touches disk/เครือข่าย ไม่ใช่ไปกรองที่ server
2. **Local-first** — ค่าเริ่มต้นไม่ส่งออก; server upload เป็น optional config
3. **LLM ในองค์กร** — workflow miner ควรรัน local (DGX Spark) ข้อมูล workflow
   ไม่ออกนอกองค์กร ตอบ PDPA purpose limitation ได้
4. **Human-in-the-loop** — ทุก workflow ต้องผ่าน human review ก่อนใช้เป็น template;
   ทุก risky action ต้องผ่าน approval gate
5. **Feedback loop** — ผลการรัน automation ป้อนกลับ miner เพื่อแก้ template

## Event schema (ปัจจุบัน)

```json
{
  "ts": "2026-01-15T01:00:00+00:00",
  "machine_id": "PILOT-001",
  "app": "chrome.exe",
  "window_title": "Mango ERP - FIN - Google Chrome",
  "url": "https://mango.spy.co.th/FIN/dashboard",
  "idle_sec": 0.0
}
```

หมายเหตุ: `url` เป็น optional field (เฉพาะ browser event และเมื่อเปิด
`capture_browser_url: true`) — เก็บเฉพาะ scheme + host + path เสมอ
ไม่มี query string / fragment / userinfo ทั้งฝั่ง agent และ server

เฟสนำจะเพิ่ม: `click`/`scroll` event types, screenshot keyframe refs