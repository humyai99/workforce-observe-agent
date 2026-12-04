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
        G -->|approved| R["Execution Runner<br/>browser-use / Playwright in sandbox VM"]
        V["Credential Vault<br/>per-task short-lived creds"] --> R
        R --> T["Target systems<br/>(ERP, internal web, SaaS)"]
    end

    R -.->|execution logs / failures| M
```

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
  "app": "excel.exe",
  "window_title": "Budget 2027.xlsx - Excel",
  "idle_sec": 0.0
}
```

เฟสนำจะเพิ่ม: `url` (browser), `click`/`scroll` event types, screenshot keyframe refs