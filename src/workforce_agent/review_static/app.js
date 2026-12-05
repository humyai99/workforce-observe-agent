"use strict";
// Review UI — all data is rendered with textContent (never innerHTML).

const $ = (s) => document.querySelector(s);
const state = { token: sessionStorage.getItem("wf_token") || "", list: [],
  filter: "all", current: null, creds: [], allowReal: false, draft: null };

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, "");
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : document.createTextNode(String(k)));
  return e;
}

function toast(msg, err = false) {
  const t = $("#toast"); t.textContent = msg; t.className = err ? "err" : ""; t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), err ? 7000 : 3000);
}

async function api(method, path, body) {
  const opt = { method, headers: { Authorization: "Bearer " + state.token } };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch("/api/" + path, opt);
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) { showLogin("token ไม่ถูกต้อง"); throw new Error("unauthorized"); }
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

function by() {
  const v = $("#by").value.trim();
  if (!v) { $("#by").focus(); throw new Error("กรุณาใส่ชื่อผู้ตรวจก่อน (มุมขวาบน)"); }
  return v;
}

async function act(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); return r; }
  catch (e) { if (e.message !== "unauthorized") toast(e.message, true); }
}

const STATUS_TH = { draft: "รอตรวจ", approved: "อนุมัติแล้ว", rejected: "ปฏิเสธ" };
const badge = (s, txt) => el("span", { class: "badge b-" + s, text: txt || STATUS_TH[s] || s });

// ------------------------------------------------------------------ login
function showLogin(msg) {
  $("#main").hidden = true; $("#login").hidden = false;
  $("#login-error").textContent = msg || "";
}
$("#login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  state.token = $("#token").value.trim();
  try { await loadList(); sessionStorage.setItem("wf_token", state.token);
    $("#login").hidden = true; $("#main").hidden = false; $("#token").value = ""; }
  catch (e) { $("#login-error").textContent = e.message; }
});
$("#logout").addEventListener("click", () => { sessionStorage.removeItem("wf_token"); state.token = ""; showLogin(); });
$("#by").value = localStorage.getItem("wf_by") || "";
$("#by").addEventListener("change", () => localStorage.setItem("wf_by", $("#by").value.trim()));

// ------------------------------------------------------------------ list
async function loadList() {
  const d = await api("GET", "workflows");
  state.list = d.workflows; state.allowReal = d.allow_real_run;
  renderList();
}
function renderList() {
  const ul = $("#wf-list"); ul.replaceChildren();
  const rows = state.list.filter((w) => state.filter === "all" || w.status === state.filter);
  if (!rows.length) ul.append(el("li", { class: "muted", text: "ไม่มีรายการ" }));
  for (const w of rows) {
    ul.append(el("li", { class: state.current && state.current.id === w.id ? "sel" : "",
      onclick: () => openWf(w.id) },
      el("div", { class: "row between" }, el("strong", { text: w.machine_id || "?" }), badge(w.status)),
      el("div", { text: w.summary || "" }),
      el("div", { class: "id", text: w.id })));
  }
}
$("#filters").addEventListener("click", (ev) => {
  const f = ev.target.dataset.f; if (!f) return;
  state.filter = f;
  for (const b of $("#filters").children) b.classList.toggle("on", b.dataset.f === f);
  renderList();
});
$("#import").addEventListener("change", async (ev) => {
  const file = ev.target.files[0]; ev.target.value = "";
  if (!file) return;
  await act(async () => {
    const spec = JSON.parse(await file.text());
    const wf = await api("POST", "import", { spec, by: by() });
    await loadList(); await openWf(wf.id);
  }, "นำเข้าแล้ว — ตรวจและแก้ขั้นตอนก่อนอนุมัติ");
});

// ------------------------------------------------------------------ detail
async function openWf(id) {
  const d = await act(() => api("GET", "workflows/" + encodeURIComponent(id)));
  if (!d) return;
  state.current = d.workflow; state.creds = d.credentials;
  state.draft = d.workflow.actions ? structuredClone(d.workflow.actions) : null;
  renderList(); renderDetail(d);
}

function renderDetail(d) {
  const w = d.workflow, box = $("#detail"); box.replaceChildren();
  box.append(el("div", { class: "row between" },
    el("h2", { text: (w.machine_id || "") + " — " + (w.source === "manual-design" ? "ออกแบบ/นำเข้า" : "สกัดจากการสังเกต") }),
    badge(w.status)));
  box.append(el("div", { class: "kv" },
    "ID", el("span", { text: w.id }),
    "สร้างเมื่อ", el("span", { text: (w.created_at || "").slice(0, 19) }),
    "ผู้ตรวจล่าสุด", el("span", { text: w.reviewer ? `${w.reviewer} (${(w.reviewed_at || "").slice(0, 19)})` : "-" }),
    "หมายเหตุ", el("span", { text: w.review_note || w.design_note || "-" })));

  if (state.draft) box.append(renderEditor(w));
  else box.append(renderSteps(w));
  if ((w.skipped || []).length) {
    box.append(el("h3", { text: "ขั้นตอนที่ bot ทำแทนไม่ได้ (โปรแกรม desktop)" }),
      el("ul", {}, w.skipped.map((s) => el("li", { text: `${s.app} — ${s.kind} "${s.element}" (${s.reason})` }))));
  }
  box.append(renderReview(w), renderPlans(d), renderRuns(d.runs));
}

function renderSteps(w) {
  return el("div", {}, el("h3", { text: "ขั้นตอนที่สกัดได้ (อ่านอย่างเดียว)" }),
    el("table", {}, el("tr", {}, el("th", { text: "#" }), el("th", { text: "โปรแกรม" }), el("th", { text: "หน้าต่าง / URL" })),
      (w.steps || []).map((s) => el("tr", {}, el("td", { class: "n", text: s.order }), el("td", { text: s.app }),
        el("td", { text: [...Object.keys(s.titles || {}), ...(s.urls || [])].join(" | ") })))));
}

// ------------------------------------------------------------------ editor
const KINDS = ["navigate", "click", "fill", "type", "select", "wait", "extract"];
const KIND_TH = { navigate: "เปิดหน้าเว็บ", click: "คลิก", fill: "กรอกช่อง", type: "พิมพ์", select: "เลือกตัวเลือก", wait: "รอ", extract: "ดึงข้อมูลหน้า" };
const isTodo = (a) => String(a.text || "").startsWith("{{FIELD:");

function renderEditor(w) {
  const wrap = el("div");
  const todo = state.draft.filter(isTodo).length;
  wrap.append(el("h3", { text: "ขั้นตอนที่ bot จะทำ (แก้ไขได้)" }));
  if (todo) wrap.append(el("div", { class: "warn", text: `มี ${todo} ช่องที่ยังไม่ได้กำหนดค่า — เลือกว่าจะกรอกข้อความคงที่ หรือใช้ credential จาก vault` }));
  if (w.status === "approved") wrap.append(el("div", { class: "muted", text: "หมายเหตุ: ถ้าบันทึกการแก้ไข workflow จะกลับเป็น 'รอตรวจ' และต้องอนุมัติใหม่" }));
  const table = el("table", {}, el("tr", {}, el("th", { text: "#" }), el("th", { text: "ทำอะไร" }),
    el("th", { text: "เป้าหมาย (selector / URL)" }), el("th", { text: "ค่า" }), el("th", { text: "" })));
  state.draft.forEach((a, i) => table.append(stepRow(a, i)));
  wrap.append(table, el("div", { class: "row", style: "margin-top:8px" },
    el("button", { class: "ghost small", text: "+ เพิ่มขั้นตอน", onclick: () => { state.draft.push({ kind: "click", selector: "" }); rerender(); } }),
    el("button", { text: "บันทึกการแก้ไข", onclick: saveActions })));
  return wrap;
}

function stepRow(a, i) {
  const set = (k, v) => { if (v === "" || v == null) delete a[k]; else a[k] = v; };
  const kind = el("select", { onchange: (e) => { const k = e.target.value; for (const key of Object.keys(a)) delete a[key]; a.kind = k; rerender(); } },
    KINDS.map((k) => el("option", { value: k, selected: k === a.kind, text: KIND_TH[k] })));
  let target = el("span", { class: "muted", text: "-" });
  if (a.kind === "navigate") target = el("input", { value: a.url || "", placeholder: "https://...", oninput: (e) => set("url", e.target.value) });
  else if (["click", "fill", "type", "select"].includes(a.kind))
    target = el("input", { value: a.selector || "", placeholder: 'role=button[name="บันทึก"]', oninput: (e) => set("selector", e.target.value) });

  let value = el("span", { class: "muted", text: "-" });
  if (a.kind === "fill" || a.kind === "type") {
    const mode = a.credential ? "cred" : "text";
    const modeSel = el("select", { onchange: (e) => { delete a.text; delete a.credential; if (e.target.value === "cred") a.credential = state.creds[0] || ""; else a.text = ""; rerender(); } },
      el("option", { value: "text", selected: mode === "text", text: "ข้อความคงที่" }),
      el("option", { value: "cred", selected: mode === "cred", text: "credential (vault)" }));
    const input = mode === "cred"
      ? el("select", { onchange: (e) => set("credential", e.target.value) },
          state.creds.length ? state.creds.map((c) => el("option", { value: c, selected: c === a.credential, text: c }))
            : el("option", { value: "", text: "(vault ว่าง)" }))
      : el("input", { value: isTodo(a) ? "" : (a.text || ""), placeholder: isTodo(a) ? "ช่อง: " + a.text.slice(8, -2) : "ข้อความที่จะกรอก",
          oninput: (e) => set("text", e.target.value) });
    value = el("div", { class: "row" }, modeSel, input);
  } else if (a.kind === "select") value = el("input", { value: a.value || "", placeholder: "ตัวเลือก", oninput: (e) => set("value", e.target.value) });
  else if (a.kind === "wait") value = el("input", { type: "number", min: "0.1", max: "60", step: "0.5", value: a.seconds || 1, oninput: (e) => set("seconds", Number(e.target.value)) });

  const move = (d) => { const j = i + d; if (j < 0 || j >= state.draft.length) return; [state.draft[i], state.draft[j]] = [state.draft[j], state.draft[i]]; rerender(); };
  return el("tr", { class: isTodo(a) ? "bad" : "" }, el("td", { class: "n", text: i + 1 }), el("td", { class: "kind" }, kind), el("td", {}, target), el("td", {}, value),
    el("td", { class: "ops" },
      el("button", { class: "ghost small", title: "ขึ้น", text: "↑", onclick: () => move(-1) }),
      el("button", { class: "ghost small", title: "ลง", text: "↓", onclick: () => move(1) }),
      el("button", { class: "danger small", title: "ลบ", text: "✕", onclick: () => { state.draft.splice(i, 1); rerender(); } })));
}

function rerender() { renderDetail(state.lastDetail); }

async function saveActions() {
  await act(async () => {
    const wf = await api("POST", `workflows/${encodeURIComponent(state.current.id)}/actions`, { actions: state.draft, by: by() });
    await loadList(); await openWf(wf.id);
  }, "บันทึกแล้ว — workflow กลับเป็น 'รอตรวจ'");
}

// ------------------------------------------------------------------ review
function renderReview(w) {
  const note = el("input", { placeholder: "หมายเหตุ (ถ้ามี)", style: "flex:1" });
  const dirty = state.draft && JSON.stringify(state.draft) !== JSON.stringify(w.actions);
  const setStatus = (status) => act(async () => {
    await api("POST", `workflows/${encodeURIComponent(w.id)}/status`, { status, note: note.value, by: by() });
    await loadList(); await openWf(w.id);
  }, status === "approved" ? "อนุมัติแล้ว" : "ปฏิเสธแล้ว");
  return el("div", {}, el("h3", { text: "ผลการตรวจ" }),
    dirty ? el("div", { class: "warn", text: "มีการแก้ไขที่ยังไม่บันทึก — กด 'บันทึกการแก้ไข' ก่อนอนุมัติ" }) : null,
    el("div", { class: "row" }, note,
      el("button", { class: "ok", text: "อนุมัติ workflow", disabled: dirty, onclick: () => setStatus("approved") }),
      el("button", { class: "danger", text: "ปฏิเสธ", onclick: () => setStatus("rejected") })));
}

function renderPlans(d) {
  const w = d.workflow, box = el("div", {}, el("h3", { text: "แผนการรัน" }));
  box.append(el("button", { class: "ghost", text: "สร้างแผนจาก workflow นี้", disabled: w.status !== "approved",
    title: w.status !== "approved" ? "ต้องอนุมัติ workflow ก่อน" : "",
    onclick: () => act(async () => { await api("POST", `workflows/${encodeURIComponent(w.id)}/plan`, { by: by() }); await openWf(w.id); }, "สร้างแผนแล้ว") }));
  for (const p of d.plans) {
    const pid = encodeURIComponent(p.plan_id);
    const needs = p.risk === "high" && !(p.approval && p.approval.decision === "approved");
    const run = (executor) => act(async () => {
      const r = await api("POST", `plans/${pid}/run`, { executor, by: by() });
      await openWf(w.id); toast(`รันเสร็จ: ${r.status}`, r.status !== "completed");
    });
    box.append(el("div", { class: "card", style: "margin-top:8px" },
      el("div", { class: "row between" }, el("strong", { text: p.plan_id }), badge(p.risk, p.risk === "high" ? "เสี่ยงสูง" : "เสี่ยงต่ำ")),
      p.risk_reasons.length ? el("ul", {}, p.risk_reasons.map((r) => el("li", { text: r }))) : null,
      el("div", { class: "muted", text: p.approval ? `ผู้อนุมัติแผน: ${p.approval.by} (${p.approval.decision}, ${p.approval.at.slice(0, 19)})` : "ยังไม่มีผู้อนุมัติแผน" }),
      el("div", { class: "row", style: "margin-top:6px" },
        needs ? el("button", { class: "ok small", text: "อนุมัติแผนเสี่ยงสูง",
          onclick: () => act(async () => { await api("POST", `plans/${pid}/approval`, { decision: "approved", by: by() }); await openWf(w.id); }, "อนุมัติแผนแล้ว") }) : null,
        el("button", { class: "small", text: "ทดลองรัน (dry-run)", disabled: needs, onclick: () => run("dry-run") }),
        state.allowReal ? el("button", { class: "danger small", text: "รันจริง (browser)", disabled: needs,
          onclick: () => confirm("รันจริงกับระบบปลายทาง?") && run("playwright") }) : null)));
  }
  return box;
}

function renderRuns(runs) {
  const box = el("div", {}, el("h3", { text: "ประวัติการรัน" }));
  if (!runs.length) return box.append(el("p", { class: "muted", text: "ยังไม่เคยรัน" })), box;
  for (const r of runs) {
    box.append(el("details", {}, el("summary", { text: `${(r.executed_at || "").slice(0, 19)} — ${r.executor} — ${r.status}${r.approved_by ? " — อนุมัติโดย " + r.approved_by : ""}` }),
      el("table", {}, (r.actions || []).map((x) => el("tr", {}, el("td", { class: "n", text: x.order }), el("td", { text: x.kind }),
        el("td", { text: x.result }), el("td", { text: x.detail || x.url || x.target || "" }))))));
  }
  return box;
}

// keep the last detail payload for local re-renders
const _render = renderDetail;
renderDetail = function (d) { state.lastDetail = d; _render(d); };

// ------------------------------------------------------------------ boot
if (state.token) loadList().then(() => { $("#main").hidden = false; }).catch(() => showLogin());
else showLogin();
