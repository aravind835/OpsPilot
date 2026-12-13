"use strict";
const $ = (sel) => document.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const chip = (v, extra = "") => v ? `<span class="chip ${esc(v)} ${extra}">${esc(String(v).replaceAll("_", " "))}</span>` : "";
const state = { key: localStorage.getItem("opspilot-key") || "", caseId: null, detail: null, tab: "overview", users: [] };

async function api(path, opts = {}) {
  const res = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", "X-API-Key": state.key, ...(opts.headers || {}) } });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || res.statusText);
  return body;
}
async function busy(fn) {
  $("#busy").hidden = false;
  try { return await fn(); } catch (e) { alert(e.message); } finally { $("#busy").hidden = true; }
}

// ---------------------------------------------------------------- bootstrap
async function init() {
  state.users = await api("/api/users");
  if (!state.users.some((u) => u.api_key === state.key)) state.key = state.users[0]?.api_key || "";
  if (state.key) localStorage.setItem("opspilot-key", state.key);
  const sel = $("#user");
  sel.innerHTML = state.users.map((u) => `<option value="${esc(u.api_key)}">${esc(u.name)} (${esc(u.role)})</option>`).join("");
  sel.value = state.key;
  sel.onchange = () => { state.key = sel.value; localStorage.setItem("opspilot-key", state.key); state.caseId = null; refreshAll(); };
  if (location.hash.length > 1) state.caseId = decodeURIComponent(location.hash.slice(1));
  window.onhashchange = () => { state.caseId = location.hash.slice(1) || null; refreshAll(); };
  const health = await api("/api/health");
  $("#mode").textContent = `${health.brain} brain · ${health.autonomy}`;
  document.querySelectorAll("nav button").forEach((b) => b.onclick = () => showView(b.dataset.view));
  document.querySelectorAll(".tab").forEach((b) => b.onclick = () => { state.tab = b.dataset.tab; renderTabs(); });
  $("#new-case").onsubmit = (e) => { e.preventDefault(); const text = $("#new-text").value.trim(); if (!text) return;
    busy(async () => { const d = await api("/api/cases", { method: "POST", body: JSON.stringify({ text }) }); $("#new-text").value = ""; state.caseId = d.case.id; await refreshAll(); }); };
  $("#composer").onsubmit = (e) => { e.preventDefault(); const text = $("#reply-text").value.trim(); if (!text) return;
    busy(async () => { await api(`/api/cases/${state.caseId}/messages`, { method: "POST", body: JSON.stringify({ text }) }); $("#reply-text").value = ""; await refreshAll(); }); };
  refreshAll();
}

function showView(name) {
  document.querySelectorAll(".view").forEach((v) => v.hidden = v.id !== `view-${name}`);
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  ({ cases: refreshAll, inbox: renderInbox, knowledge: renderKnowledge, metrics: renderMetrics, admin: renderAdmin })[name]();
}

async function refreshAll() {
  const cases = await api("/api/cases");
  $("#case-list").innerHTML = cases.map((c) => `
    <div class="case-item ${c.id === state.caseId ? "active" : ""}" data-id="${esc(c.id)}">
      <div class="t">${esc(c.title)}</div>
      <div class="meta">${esc(c.id)} · ${esc(c.requester)} ${c.degraded ? "· degraded" : ""}</div>
      <div>${chip(c.status)} ${chip(c.classification)} ${c.confidence != null ? `<span class="meta">${Math.round(c.confidence * 100)}%</span>` : ""}</div>
    </div>`).join("") || `<p class="muted">No requests yet.</p>`;
  document.querySelectorAll(".case-item").forEach((el) => el.onclick = () => { state.caseId = el.dataset.id; refreshAll(); });
  const pending = await api("/api/approvals").catch(() => []);
  $("#inbox-count").textContent = pending.length || "";
  if (state.caseId) {
    state.detail = await api(`/api/cases/${state.caseId}`);
    renderThread();
    renderTabs();
  } else {
    $("#messages").innerHTML = ""; $("#composer").hidden = true; $("#tab-body").innerHTML = "";
  }
}

// ---------------------------------------------------------------- conversation
function renderThread() {
  const d = state.detail;
  $("#thread-head").innerHTML = `<strong>${esc(d.case.id)}</strong> ${esc(d.case.title)}<div class="meta">raised by ${esc(d.requester)} · ${chip(d.case.status)} ${chip(d.case.classification)}</div>`;
  $("#messages").innerHTML = d.messages.map((m) => `
    <div class="msg ${esc(m.role)}"><div class="from">${esc(m.role === "agent" ? "OpsPilot" : m.author_name)} · ${esc(m.created_at.slice(11, 19))}</div>${esc(m.content)}</div>`).join("");
  $("#messages").scrollTop = 1e9;
  $("#composer").hidden = false;
}

// ---------------------------------------------------------------- side panel
function renderTabs() {
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.tab));
  if (!state.detail) return;
  $("#tab-body").innerHTML = ({ overview, investigation, prd, pr, tickets, auditTab })[state.tab === "audit" ? "auditTab" : state.tab](state.detail);
  bindPanelActions();
}

function approvalsBlock(d) {
  const pending = d.approvals.filter((a) => a.status === "pending");
  if (!pending.length) return "";
  const perm = { pr: "pr:review", prd: "prd:approve", compliance_exception: "compliance:approve" };
  return `<h3>Pending approvals</h3>` + pending.map((a) => `
    <div class="card"><div>${chip(a.kind)} <strong>${esc(a.id)}</strong> → ${esc(a.required_role)}</div>
      <div class="small" style="white-space:pre-wrap">${esc(a.summary)}</div>
      ${a.kind === "conflict" || !d.can[perm[a.kind]] ? `<div class="small muted">${a.kind === "conflict" ? "Resolve each conflict in the PRD tab." : `Waiting for the ${esc(a.required_role)} team.`}</div>` : ""}
      ${a.kind !== "conflict" && d.can[perm[a.kind]] ? `<div class="row"><input placeholder="comment" id="c-${esc(a.id)}">
        <button class="btn small" data-approve="${esc(a.id)}">Approve</button>
        <button class="btn small danger" data-reject="${esc(a.id)}">Reject</button></div>` : ""}
    </div>`).join("");
}

function overview(d) {
  const s = d.state;
  const facts = Object.entries(s.facts).filter(([k]) => k !== "requirements");
  return `
    <h3>Phase</h3><div>${chip(s.phase)} cycle ${s.cycle} ${s.degraded ? chip("degraded") : ""}
      <span class="meta">· ${s.question_rounds} question round(s) · tools ${d.usage.tools.calls} (${d.usage.tools.errors} errors) · LLM ${d.usage.llm.tokens} tokens $${Number(d.usage.llm.cost).toFixed(4)}</span></div>
    ${approvalsBlock(d)}
    <h3>Classification history</h3>
    ${s.classification_history.map((c) => `<div class="card">${chip(c.type)} <strong>${Math.round(c.confidence * 100)}%</strong> <span class="meta">turn ${c.turn}${c.by ? " · human" : ""}</span><div class="small">${esc(c.rationale)}</div></div>`).join("") || "<p class='muted'>Not classified yet.</p>"}
    ${d.can["classification:override"] ? `<div class="row inline"><select id="ov-type">${["bug", "feature", "enhancement", "config_or_operational", "duplicate"].map((t) => `<option>${t}</option>`).join("")}</select>
      <input id="ov-comment" placeholder="why (teaches the system)"><button class="btn small secondary" id="ov-go">Override</button></div>` : ""}
    <h3>Facts gathered</h3>
    <table>${facts.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(typeof v.value === "object" ? JSON.stringify(v.value) : v.value)} ${v.confidence === "low" ? chip("low confidence") : ""}${v.previous !== undefined ? `<div class="meta">was: ${esc(v.previous)}</div>` : ""}</td></tr>`).join("") || "<tr><td class='muted'>none</td></tr>"}</table>
    <h3>Questions asked</h3>
    ${s.asked.map((q) => `<div class="small">#${q.round} [${esc(q.slots.join(", "))}]</div>`).join("") || "<p class='muted small'>none</p>"}
    <h3>Similar cases</h3>
    ${s.similar.map((c) => `<div class="small">${esc(c.id)} ${esc(c.title)} · score ${c.score} ${c.open ? "" : "(closed)"}</div>`).join("") || "<p class='muted small'>none</p>"}
    <h3>Knowledge consulted</h3>
    ${s.kb_hits.map((h) => `<div class="small">${chip(h.kind)} ${esc(h.title)} ${h.stale ? chip("stale") : ""} ${h.conflicts_with.length ? chip("conflicting source") : ""}</div>`).join("") || "<p class='muted small'>none</p>"}`;
}

function investigation(d) {
  const s = d.state;
  return `
    <h3>Evidence</h3>
    ${s.evidence.map((e) => `<div class="card small"><strong>${esc(e.id)}</strong> ${chip(e.tool)} <span class="meta">cycle ${e.cycle}</span><div>${esc(e.summary)}</div></div>`).join("") || "<p class='muted'>No evidence collected.</p>"}
    <h3>Hypotheses</h3>
    ${s.hypotheses.map((h) => `<div class="card small">${chip(h.status)} ${esc(h.statement)}<div class="meta">${esc(h.evidence.join("; "))}</div></div>`).join("") || "<p class='muted'>none</p>"}
    <h3>Fix attempts (isolated workspaces)</h3>
    ${s.fix_attempts.map((a) => `<div class="card small">#${a.n} ${chip(a.status)} ${esc(a.hypothesis)}
      ${a.tests ? `<div class="meta">tests: ${a.tests.ran} ran, failed: ${esc(a.tests.failed.join(", ") || "none")}</div>` : ""}
      <pre>${esc(a.diff)}</pre></div>`).join("") || "<p class='muted'>none</p>"}
    ${s.previous_cycles.length ? `<h3>Previous cycles (reopened)</h3>` + s.previous_cycles.map((c) => `<div class="card small">cycle ${c.cycle}: ${esc(c.reason)}<div class="meta">${esc(c.hypotheses.join(" | "))}</div></div>`).join("") : ""}`;
}

function prd(d) {
  if (!d.prd_versions.length) return "<p class='muted'>No PRD for this case.</p>";
  const cur = d.prd_versions[d.prd_versions.length - 1];
  const c = cur.content;
  const name = (id) => d.user_names[id] || id;
  const list = (v) => Array.isArray(v) ? `<ul>${v.map((x) => `<li>${esc(typeof x === "object" ? Object.values(x).join(" · ") : x)}</li>`).join("")}</ul>` : `<p>${esc(v)}</p>`;
  const conflicts = d.conflicts.map((x) => `<div class="card">${chip(x.status, "conflict")} <strong>${esc(x.id)}</strong> ${esc(x.topic)}
      <div class="small">agreed: <strong>${esc(x.existing.value)}</strong> (${esc(name(x.existing.by))}) vs proposed: <strong>${esc(x.proposed.value)}</strong> (${esc(name(x.proposed.by))})</div>
      <div class="small muted">${esc(x.proposed.statement)}</div>
      ${x.status === "open" && d.can["conflict:resolve"] ? `<div class="row inline"><select id="cf-choice-${esc(x.id)}"><option value="keep">keep agreed</option><option value="accept">accept proposal</option><option value="custom">custom</option></select>
        <input id="cf-value-${esc(x.id)}" placeholder="custom value"><input id="cf-why-${esc(x.id)}" placeholder="rationale (required)">
        <button class="btn small" data-resolve="${esc(x.id)}">Resolve</button></div>` : `<div class="small">${esc(x.resolution || "")}</div>`}</div>`).join("");
  return `
    ${approvalsBlock(d)}
    <h3>${esc(cur.prd_id)} v${cur.version} ${chip(cur.status)}</h3><div class="small muted">${esc(cur.change_note)}</div>
    ${conflicts ? `<h3>Conflicts</h3>${conflicts}` : ""}
    <h3>Decisions</h3>
    ${(c.decisions || []).map((x) => `<div class="card small">${esc(x.id)} <strong>${esc(x.topic)}</strong> = ${esc(x.value)} ${chip(x.status)} ${x.contested_by ? chip("contested") : ""}
      <table>${x.history.map((h) => `<tr><td>${chip(h.status)}</td><td>${esc(h.value)}</td><td>${esc(name(h.by))}</td><td class="meta">${esc(h.note || "")}</td></tr>`).join("")}</table></div>`).join("") || "<p class='muted small'>none</p>"}
    ${["problem_statement", "affected_users", "goals", "constraints", "current_state", "proposed_solution", "alternatives_considered", "requirements", "edge_cases", "acceptance_criteria", "success_metrics", "dependencies", "risks", "open_questions", "assumptions", "engineering_tickets"]
      .filter((k) => c[k] && (!Array.isArray(c[k]) || c[k].length)).map((k) => `<h3>${esc(k.replaceAll("_", " "))}</h3>${list(c[k])}`).join("")}
    <h3>Version history</h3>
    ${d.prd_versions.map((v) => `<div class="small">v${v.version} ${chip(v.status)} ${esc(v.change_note)} <span class="meta">${esc(name(v.created_by))}</span></div>`).join("")}`;
}

function pr(d) {
  if (!d.pull_requests.length) return "<p class='muted'>No pull request.</p>";
  return d.pull_requests.map((p) => `
    <h3>${esc(p.id)} ${chip(p.status)}</h3><div><strong>${esc(p.title)}</strong></div>
    <div class="small" style="white-space:pre-wrap">${esc(p.summary)}</div>
    <h3>Diff</h3><pre>${esc(p.diff)}</pre>
    <div class="meta">tests: ${p.test_report ? `${p.test_report.ran} ran, ${p.test_report.passed ? "all passing" : "failing"}` : "n/a"}${p.review_comment ? ` · review: ${esc(p.review_comment)}` : ""}</div>`).join("") + approvalsBlock(d);
}

function tickets(d) {
  if (!d.tickets.length) return "<p class='muted'>No tickets.</p>";
  return d.tickets.map((t) => `<div class="card">${chip(t.kind)} <strong>${esc(t.id)}</strong> ${chip(t.status)} → ${esc(t.assignee_role)}
    <div><strong>${esc(t.title)}</strong></div>${t.blocked_reason ? `<div class="error small">blocked: ${esc(t.blocked_reason)}</div>` : ""}
    <details><summary class="small">details</summary><pre>${esc(t.description)}</pre></details>
    ${d.can["ticket:update"] ? `<div class="row inline"><select id="tk-${esc(t.id)}">${["todo", "in_progress", "blocked", "done"].map((s) => `<option ${s === t.status ? "selected" : ""}>${s}</option>`).join("")}</select>
      <input id="tkr-${esc(t.id)}" placeholder="blocked reason / note"><button class="btn small" data-ticket="${esc(t.id)}">Update</button></div>` : ""}</div>`).join("");
}

function auditTab(d) {
  return `<table>${d.audit.map((a) => `<tr><td class="meta">${esc(a.ts.slice(11, 19))}</td><td>${esc(a.actor)}</td><td><strong>${esc(a.action)}</strong>
    <div class="small muted">${esc(a.detail.thought || "")}</div>${a.detail.error ? `<div class="small error">${esc(a.detail.error)}</div>` : ""}
    <details><summary class="small">detail</summary><pre>${esc(JSON.stringify(a.detail, null, 1))}</pre></details></td></tr>`).join("")}</table>`;
}

function bindPanelActions() {
  document.querySelectorAll("[data-approve],[data-reject]").forEach((b) => b.onclick = () => {
    const id = b.dataset.approve || b.dataset.reject;
    const comment = ($(`#c-${id}`) || {}).value || "";
    busy(async () => { await api(`/api/approvals/${id}`, { method: "POST", body: JSON.stringify({ decision: b.dataset.approve ? "approve" : "reject", comment }) }); await refreshAll(); });
  });
  document.querySelectorAll("[data-resolve]").forEach((b) => b.onclick = () => {
    const id = b.dataset.resolve;
    busy(async () => { await api(`/api/conflicts/${id}/resolve`, { method: "POST", body: JSON.stringify({ choice: $(`#cf-choice-${id}`).value, value: $(`#cf-value-${id}`).value || null, rationale: $(`#cf-why-${id}`).value }) }); await refreshAll(); });
  });
  document.querySelectorAll("[data-ticket]").forEach((b) => b.onclick = () => {
    const id = b.dataset.ticket; const status = $(`#tk-${id}`).value; const note = $(`#tkr-${id}`).value;
    busy(async () => { await api(`/api/tickets/${id}`, { method: "PATCH", body: JSON.stringify({ status, note, blocked_reason: status === "blocked" ? note : null }) }); await refreshAll(); });
  });
  const ov = $("#ov-go");
  if (ov) ov.onclick = () => busy(async () => { await api(`/api/cases/${state.caseId}/classification`, { method: "POST", body: JSON.stringify({ type: $("#ov-type").value, comment: $("#ov-comment").value || "manual correction" }) }); await refreshAll(); });
}

// ---------------------------------------------------------------- other pages
async function renderInbox() {
  const rows = await api("/api/approvals");
  $("#view-inbox").innerHTML = `<h2>Pending approvals</h2>` + (rows.map((a) => `<div class="card">${chip(a.kind)} <strong>${esc(a.id)}</strong> on
    <a href="#" data-open="${esc(a.case_id)}">${esc(a.case_id)}</a> → ${esc(a.required_role)} <span class="meta">${esc(a.requested_at)}</span>
    <div class="small" style="white-space:pre-wrap">${esc(a.summary)}</div></div>`).join("") || "<p class='muted'>Nothing waiting.</p>");
  document.querySelectorAll("[data-open]").forEach((l) => l.onclick = (e) => { e.preventDefault(); state.caseId = l.dataset.open; showView("cases"); });
}

async function renderKnowledge() {
  const el = $("#view-knowledge");
  el.innerHTML = `<h2>Knowledge</h2><div class="row inline"><input id="kq" placeholder="search rules, docs, past bugs, PRDs" style="width:420px"><button class="btn" id="kgo">Search</button></div><div id="kres"></div>`;
  const show = async () => {
    const q = $("#kq").value;
    const rows = await api(`/api/knowledge?q=${encodeURIComponent(q)}`);
    $("#kres").innerHTML = `<table><tr><th>id</th><th>kind</th><th>title</th><th>topic</th><th>v</th><th>status / score</th></tr>${rows.map((r) => `<tr><td>${esc(r.id)}</td><td>${chip(r.kind)}</td><td>${esc(r.title)}${r.snippet ? `<div class="small muted">${esc(r.snippet)}</div>` : ""}</td><td>${esc(r.topic)}</td><td>${esc(r.version)}</td><td>${r.status ? chip(r.status) : r.score} ${r.conflicts_with && r.conflicts_with.length ? chip("conflicts " + r.conflicts_with.join(",")) : ""} ${r.stale ? chip("stale") : ""}</td></tr>`).join("")}</table>`;
  };
  $("#kgo").onclick = show; show();
}

async function renderMetrics() {
  const el = $("#view-metrics");
  try {
    const m = await api("/api/metrics");
    const tbl = (rows) => `<table>${rows.map((r) => `<tr>${Object.values(r).map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</table>`;
    el.innerHTML = `<h2>Metrics</h2><div class="grid2">
      <div class="card"><h3>Cases by phase</h3>${tbl(m.cases_by_phase)}</div>
      <div class="card"><h3>Cases by type</h3>${tbl(m.cases_by_type)}</div>
      <div class="card"><h3>Decisions</h3><table><tr><td>reclassifications</td><td>${m.reclassifications}</td></tr><tr><td>human overrides</td><td>${m.human_overrides}</td></tr><tr><td>escalations</td><td>${m.escalations}</td></tr><tr><td>approvals pending</td><td>${m.approvals_pending}</td></tr><tr><td>avg question rounds / case</td><td>${m.questions_per_case}</td></tr><tr><td>policy refusals</td><td>${m.policy_refusals}</td></tr><tr><td>brain failures (fallbacks)</td><td>${m.brain_failures}</td></tr></table></div>
      <div class="card"><h3>LLM usage</h3>${tbl([m.llm])}</div>
      <div class="card"><h3>Pull requests</h3>${tbl(m.pull_requests)}<h3>Conflicts</h3>${tbl(m.conflicts)}</div>
      <div class="card"><h3>Tool calls</h3><table><tr><th>tool</th><th>calls</th><th>errors</th><th>avg ms</th></tr>${m.tool_calls.map((r) => `<tr><td>${esc(r.tool)}</td><td>${r.calls}</td><td>${r.errors}</td><td>${r.avg_ms}</td></tr>`).join("")}</table></div></div>`;
  } catch (e) { el.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}

async function renderAdmin() {
  const el = $("#view-admin");
  let faults = null;
  try { faults = await api("/api/admin/faults"); } catch (e) { /* not an admin */ }
  el.innerHTML = `<h2>Operations</h2>
    <div class="card"><h3>Follow-up sweep</h3><p class="small">Chases approvals, nudges silent requesters, surfaces blockers, requests validation. Simulate time passing to see SLA behaviour.</p>
      <div class="row inline">hours ahead <input id="fh" type="number" value="0" style="width:90px"><button class="btn" id="fgo">Run</button></div><pre id="fout" hidden></pre></div>
    ${faults ? `<div class="card"><h3>Fault injection</h3>${faults.known.map((f) => `<label class="row"><input type="checkbox" data-fault="${esc(f)}" ${faults.active.includes(f) ? "checked" : ""} style="width:auto"> ${esc(f)}</label>`).join("")}</div>
      <div class="card"><h3>Reset demo data</h3><button class="btn danger" id="reset">Reset everything</button></div>` : "<p class='muted'>Sign in as Platform Admin for fault injection and reset.</p>"}`;
  $("#fgo").onclick = () => busy(async () => { const r = await api("/api/followups/run", { method: "POST", body: JSON.stringify({ hours_ahead: Number($("#fh").value) }) }); $("#fout").hidden = false; $("#fout").textContent = JSON.stringify(r.actions, null, 1); });
  document.querySelectorAll("[data-fault]").forEach((c) => c.onchange = () => api("/api/admin/faults", { method: "POST", body: JSON.stringify({ name: c.dataset.fault, on: c.checked }) }));
  const r = $("#reset");
  if (r) r.onclick = () => confirm("Delete all cases and restore the sandbox?") && busy(async () => { await api("/api/admin/reset", { method: "POST" }); state.caseId = null; alert("Reset done"); });
}

init();
