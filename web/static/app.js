/*
 * web/static/app.js — Interactive Case, PRD, PR, Audit & Eval Console
 *
 * WHAT: Connects the browser workspace to Flask REST APIs, supports role
 *       switching, mandatory scenario launchers, conflict resolution, PR review,
 *       feedback capture, failure injection, and live AI eval execution.
 */

let currentCaseId = null;
let currentBundle = null;

const SCENARIOS = {
  1: { title: "Collection Dashboard Mismatch", description: "The collection dashboard is showing incorrect numbers.", role: "requester", actor: "ops_neha" },
  2: { title: "AI Agent Productivity", description: "We need AI to improve agent productivity.", role: "requester", actor: "pm_riya" },
  3: { title: "7 PM Outbound Calling Block", description: "The system is not allowing agents to call customers after 7 PM. Please fix this.", role: "requester", actor: "ops_vikram" },
  4: { title: "Report Download Feature", description: "We need an option to download reports.", role: "requester", actor: "ops_anita" },
  5: { title: "Reconciliation Net Recovery Bug", description: "Reconciliation net recovery calculation is wrong when pending or reversed payments exist.", role: "requester", actor: "fin_arjun" }
};

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts
  });
  const data = await res.json();
  if (!res.ok) {
    alert(data.message || data.error || "Request failed");
    throw new Error(data.message || "API error");
  }
  return data;
}

function actorPayload() {
  return {
    actor_id: document.getElementById("actorId").value.trim() || "user_1",
    actor_role: document.getElementById("actorRole").value
  };
}

async function loadHealthAndCases() {
  const health = await api("/api/health");
  document.getElementById("providerBadge").textContent = `provider: ${health.llm_provider}`;
  document.getElementById("failureMode").value = health.failure_mode;
  const { cases } = await api("/api/cases");
  const list = document.getElementById("caseList");
  list.innerHTML = cases.map(c => `
    <div class="case-item ${c.id === currentCaseId ? "active" : ""}" onclick="selectCase('${c.id}')">
      <div class="title">${escapeHtml(c.title)}</div>
      <div class="sub">
        <span>${c.status}</span>
        <span>${c.classification || "unclassified"} · $${Number(c.total_cost_usd || 0).toFixed(4)}</span>
      </div>
    </div>
  `).join("") || "<p class='mono'>No cases yet.</p>";
}

async function selectCase(caseId) {
  currentCaseId = caseId;
  currentBundle = await api(`/api/cases/${caseId}`);
  renderBundle(currentBundle);
  await loadHealthAndCases();
}

function renderBundle(b) {
  document.getElementById("emptyState").classList.add("hidden");
  document.getElementById("caseDetail").classList.remove("hidden");
  const c = b.case;
  document.getElementById("detailId").textContent = c.id;
  const st = document.getElementById("detailStatus");
  st.textContent = c.status;
  st.className = `status-pill ${c.status}`;
  document.getElementById("detailClass").textContent = c.classification ? `${c.classification} (${Math.round((c.classification_confidence || 0) * 100)}%)` : "unclassified";
  document.getElementById("detailMetrics").textContent = `${c.total_tokens} tok · $${Number(c.total_cost_usd).toFixed(4)} · ${c.total_latency_ms}ms`;
  document.getElementById("detailTitle").textContent = c.title;

  const valBox = document.getElementById("validationActions");
  if (c.status === "VERIFYING") valBox.classList.remove("hidden");
  else valBox.classList.add("hidden");

  // Context strip
  const ctx = b.context || {};
  document.getElementById("contextStrip").innerHTML = `
    <strong>Known Facts:</strong> ${escapeHtml(JSON.stringify(ctx.known_facts || {}))}
    ${(ctx.assumptions_challenged || []).length ? `<br/><strong>Assumptions Challenged:</strong> ${escapeHtml(ctx.assumptions_challenged.join(" | "))}` : ""}
    ${(ctx.open_questions || []).length ? `<br/><strong>Open Questions:</strong> ${escapeHtml(ctx.open_questions.join(" | "))}` : ""}
  `;

  // Messages
  document.getElementById("messagesBox").innerHTML = b.messages.map(m => `
    <div class="msg ${m.sender_role === "agent_service" ? "agent" : m.thread_type}">
      <div class="msg-meta">[${m.thread_type}] ${escapeHtml(m.sender_id)} (${m.sender_role}) · ${m.created_at.slice(11, 19)}</div>
      <div>${escapeHtml(m.content)}</div>
    </div>
  `).join("");

  // PRD, Decisions & Conflicts
  const prdHtml = [];
  if (b.conflicts.length) {
    prdHtml.push(b.conflicts.map(cf => `
      <div class="card conflict">
        <h3>Conflict ${cf.id} (${cf.status})</h3>
        <p><strong>Locked (${escapeHtml(cf.existing_owner)}):</strong> ${escapeHtml(cf.existing_position)}</p>
        <p><strong>Incoming (${escapeHtml(cf.incoming_owner)} / ${cf.incoming_role}):</strong> ${escapeHtml(cf.incoming_claim)}</p>
        <p><strong>Impact:</strong> ${escapeHtml(cf.impact_summary)}</p>
        ${cf.status === "OPEN" ? `
          <button class="btn secondary" onclick="resolveConflict('${cf.id}', false)">Keep Locked Decision</button>
          <button class="btn danger" onclick="resolveConflict('${cf.id}', true)">Adopt Incoming (Supersede)</button>
        ` : `<p class="mono">Resolved by ${escapeHtml(cf.resolved_by || "")}: ${escapeHtml(cf.resolution_notes || "")}</p>`}
      </div>
    `).join(""));
  }
  if (b.agreed_decisions.length) {
    prdHtml.push(`<div class="card locked"><h3>Agreed Decisions Ledger (No Silent Overwrites)</h3>${
      b.agreed_decisions.map(d => `<p><span class="mono">[${d.status}]</span> <strong>${escapeHtml(d.topic)}:</strong> ${escapeHtml(d.statement)} <em>(${escapeHtml(d.agreed_by)})</em></p>`).join("")
    }</div>`);
  }
  if (b.latest_prd) {
    const p = b.latest_prd;
    prdHtml.push(`<div class="card"><h3>PRD v${p.version} (${p.approval_status})</h3><pre>${escapeHtml(JSON.stringify(p.sections, null, 2))}</pre></div>`);
  }
  if (b.approvals.length) {
    prdHtml.push(b.approvals.map(a => `
      <div class="card">
        <strong>Approval ${a.id}</strong> (${a.artifact_type} -> ${a.target_role}): <strong>${a.status}</strong>
        ${a.status === "PENDING" ? `
          <div style="margin-top:8px;">
            <button class="btn primary" onclick="decideApproval('${a.id}', true)">Approve (as active role)</button>
            <button class="btn danger" onclick="decideApproval('${a.id}', false)">Reject</button>
          </div>` : ""}
      </div>
    `).join(""));
  }
  document.getElementById("tab-prd").innerHTML = prdHtml.join("") || "<div class='card'>No PRD or conflicts recorded for this case yet.</div>";

  // Engineering PRs, Tickets & Feedback
  const engHtml = [];
  if (b.pull_requests.length) {
    engHtml.push(b.pull_requests.map(pr => `
      <div class="card">
        <h3>${pr.id}: ${escapeHtml(pr.title)} (${pr.status})</h3>
        <p><strong>Branch:</strong> <span class="mono">${escapeHtml(pr.branch_name)}</span> | <strong>Tests Passed:</strong> ${pr.tests_passed ? "YES" : "NO"}</p>
        <p><strong>Root Cause:</strong> ${escapeHtml(pr.root_cause)}</p>
        <pre>${escapeHtml(pr.diff_text)}</pre>
        <pre>${escapeHtml(pr.test_summary)}</pre>
        ${pr.status === "AWAITING_REVIEW" ? `
          <button class="btn primary" onclick="reviewPR('${pr.id}', true)">Approve &amp; Merge PR</button>
          <button class="btn danger" onclick="reviewPR('${pr.id}', false)">Reject PR</button>
        ` : ""}
      </div>
    `).join(""));
  }
  if (b.tickets.length) {
    engHtml.push(b.tickets.map(t => `
      <div class="card">
        <h3>${t.id}: ${escapeHtml(t.title)} (${t.status})</h3>
        <p>${escapeHtml(t.description)}</p>
        <pre>${escapeHtml(JSON.stringify({ acceptance_criteria: t.acceptance_criteria, dossier: t.investigation_dossier }, null, 2))}</pre>
        ${t.status !== "DONE" ? `<button class="btn primary" onclick="completeTicket('${t.id}')">Mark Ticket Done</button>` : ""}
      </div>
    `).join(""));
  }
  engHtml.push(`
    <div class="card">
      <h3>Submit Human Correction (Continuous Learning)</h3>
      <input id="fbAction" placeholder="Incorrect AI action (e.g., Treated 7 PM block as bug)" style="width:100%;margin-bottom:6px;" />
      <input id="fbCorrection" placeholder="Correct behavior (e.g., Check RULE-COMP-001 first)" style="width:100%;margin-bottom:6px;" />
      <input id="fbReason" placeholder="Reason / business rule reference" style="width:100%;margin-bottom:6px;" />
      <button class="btn secondary" onclick="submitFeedback()">Record Correction into KB</button>
      ${b.feedback.map(f => `<p class="mono">Recorded ${f.id}: ${escapeHtml(f.human_correction)}</p>`).join("")}
    </div>
  `);
  document.getElementById("tab-eng").innerHTML = engHtml.join("");

  // Classification History & Audit Trace
  const traceHtml = [
    `<div class="card"><h3>Classification &amp; Reclassification History</h3>${
      b.classification_history.map(h => `
        <p><strong>${h.previous_label || "none"} → ${h.new_label}</strong> (${Math.round(h.confidence * 100)}%)<br/>
        ${escapeHtml(h.rationale)}<br/><span class="mono">Evidence: ${escapeHtml(JSON.stringify(h.evidence_refs))}</span></p>
      `).join("") || "<p>No classification yet.</p>"
    }</div>`,
    `<div class="card"><h3>Follow-up Nudges (${b.followups.length})</h3>${
      b.followups.map(n => `<p class="mono">[${n.target_role}] ${escapeHtml(n.message)}</p>`).join("") || "<p>None triggered yet.</p>"
    }</div>`,
    `<div class="card"><h3>Audit Trace (${b.audit_events.length} events)</h3><pre>${
      escapeHtml(b.audit_events.map(e => `${e.created_at.slice(11,19)} | ${e.event_type} | tool=${e.tool_name || "-"} | tier=${e.model_tier || "-"} | ${e.latency_ms}ms | ${JSON.stringify(e.payload)}`).join("\n"))
    }</pre></div>`
  ];
  document.getElementById("tab-trace").innerHTML = traceHtml.join("");
}

async function loadKbAndWorkflow() {
  const [kbRes, wfRes] = await Promise.all([api("/api/knowledge?include_deprecated=true"), api("/api/config/workflows")]);
  document.getElementById("tab-kb").innerHTML = `
    <div class="card">
      <h3>Tiered Knowledge Base (Active &amp; Deprecated)</h3>
      ${kbRes.results.map(k => `<p><strong>[Tier ${k.authority_tier} · ${k.kind} · ${k.status}]</strong> ${escapeHtml(k.id)} — ${escapeHtml(k.title)}<br/><span class="mono">${escapeHtml(k.content)}</span></p>`).join("")}
    </div>
    <div class="card">
      <h3>Live Declarative Workflow Config (workflows.yaml)</h3>
      <textarea id="wfYamlEditor" rows="16" style="width:100%;font-family:monospace;">${escapeHtml(wfRes.yaml)}</textarea>
      <button class="btn primary" onclick="saveWorkflows()" style="margin-top:8px;">Save Workflow YAML (requires compliance_admin)</button>
    </div>
  `;
}

async function saveWorkflows() {
  const yamlText = document.getElementById("wfYamlEditor").value;
  await api("/api/config/workflows", { method: "PUT", body: JSON.stringify({ ...actorPayload(), yaml: yamlText }) });
  alert("workflows.yaml updated live!");
}

async function resolveConflict(conflictId, adoptIncoming) {
  const bundle = await api(`/api/cases/${currentCaseId}/conflicts/${conflictId}/resolve`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), adopt_incoming: adoptIncoming, notes: "Resolved via UI" })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
}

async function decideApproval(approvalId, approved) {
  const bundle = await api(`/api/cases/${currentCaseId}/approvals/${approvalId}`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), approved, notes: approved ? "Approved in UI" : "Changes requested" })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
}

async function reviewPR(prId, merge) {
  const bundle = await api(`/api/cases/${currentCaseId}/prs/${prId}/review`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), merge })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
}

async function completeTicket(ticketId) {
  const bundle = await api(`/api/cases/${currentCaseId}/tickets/${ticketId}/complete`, {
    method: "POST",
    body: JSON.stringify(actorPayload())
  });
  renderBundle(bundle);
  await loadHealthAndCases();
}

async function submitFeedback() {
  await api(`/api/cases/${currentCaseId}/feedback`, {
    method: "POST",
    body: JSON.stringify({
      ...actorPayload(),
      ai_action: document.getElementById("fbAction").value,
      human_correction: document.getElementById("fbCorrection").value,
      reason: document.getElementById("fbReason").value
    })
  });
  await selectCase(currentCaseId);
  await loadKbAndWorkflow();
}

function escapeHtml(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

// Event bindings
document.getElementById("createCaseBtn").onclick = async () => {
  const title = document.getElementById("newTitle").value.trim();
  const description = document.getElementById("newDesc").value.trim();
  if (!description) return alert("Enter a problem description.");
  const bundle = await api("/api/cases", {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), title, description })
  });
  document.getElementById("newTitle").value = "";
  document.getElementById("newDesc").value = "";
  currentCaseId = bundle.case.id;
  renderBundle(bundle);
  await loadHealthAndCases();
};

document.querySelectorAll(".chip[data-scenario]").forEach(btn => {
  btn.onclick = async () => {
    const s = SCENARIOS[btn.dataset.scenario];
    document.getElementById("actorRole").value = s.role;
    document.getElementById("actorId").value = s.actor;
    const bundle = await api("/api/cases", {
      method: "POST",
      body: JSON.stringify({ actor_id: s.actor, actor_role: s.role, title: s.title, description: s.description })
    });
    currentCaseId = bundle.case.id;
    renderBundle(bundle);
    await loadHealthAndCases();
  };
});

document.getElementById("sendReplyBtn").onclick = async () => {
  const content = document.getElementById("replyInput").value.trim();
  if (!content || !currentCaseId) return;
  const bundle = await api(`/api/cases/${currentCaseId}/messages`, {
    method: "POST",
    body: JSON.stringify({
      ...actorPayload(),
      thread_type: document.getElementById("threadType").value,
      content
    })
  });
  document.getElementById("replyInput").value = "";
  renderBundle(bundle);
  await loadHealthAndCases();
};

document.getElementById("confirmFixBtn").onclick = async () => {
  const bundle = await api(`/api/cases/${currentCaseId}/validate`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), resolved: true, notes: "Verified fixed" })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
};

document.getElementById("reopenFixBtn").onclick = async () => {
  const bundle = await api(`/api/cases/${currentCaseId}/validate`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), resolved: false, notes: "Issue still reproducing in production" })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
};

document.getElementById("failureMode").onchange = async (e) => {
  await api("/api/failure-injection", { method: "POST", body: JSON.stringify({ mode: e.target.value }) });
};

document.getElementById("followupBtn").onclick = async () => {
  const res = await api("/api/followups/sweep", { method: "POST", body: "{}" });
  alert(`Follow-up sweep emitted ${res.count} nudges.`);
  if (currentCaseId) await selectCase(currentCaseId);
};

document.getElementById("evalBtn").onclick = async () => {
  const box = document.getElementById("evalOutput");
  box.classList.remove("hidden");
  box.innerHTML = "<p>Running AI Evaluation Suite...</p>";
  const report = await api("/api/evals/run", { method: "POST", body: "{}" });
  box.innerHTML = `<h3>AI Evaluation Results: ${report.passed}/${report.total} passed</h3><pre>${escapeHtml(JSON.stringify(report, null, 2))}</pre>`;
};

document.getElementById("refreshCasesBtn").onclick = loadHealthAndCases;

document.querySelectorAll(".tab").forEach(tab => {
  tab.onclick = async () => {
    document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
    document.querySelectorAll(".tab-body").forEach(b => b.classList.remove("active"));
    tab.classList.add("active");
    document.getElementById(`tab-${tab.dataset.tab}`).classList.add("active");
    if (tab.dataset.tab === "kb") await loadKbAndWorkflow();
  };
});

loadHealthAndCases();
loadKbAndWorkflow();
