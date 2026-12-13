/*
 * web/static/app.js — Interactive Control Plane Client
 *
 * WHAT: Connects the browser UI to Flask API endpoints with toast feedback,
 *       loading states, human-readable PRD/diff/audit renderers, role hints,
 *       quick reply suggestions, and theme persistence.
 */

let currentCaseId = null;
let currentBundle = null;
let allCases = [];
let selectedPrdVersion = null;

const ROLE_INFO = {
  requester: {
    defaultId: "ops_neha",
    hint: "Ops Requester: Submit issues, reply to clarifications, confirm resolved fixes, or reopen broken deliveries."
  },
  pm: {
    defaultId: "pm_riya",
    hint: "Product Manager: Resolve requirement conflicts, approve/reject PRDs, and decompose approved specs into tickets."
  },
  engineer: {
    defaultId: "eng_raj",
    hint: "Engineer: Review and merge/reject AI sandbox Pull Requests, inspect diffs/tests, and complete tickets."
  },
  compliance_admin: {
    defaultId: "comp_admin",
    hint: "Compliance Admin: Approve policy exceptions, resolve compliance conflicts, and edit live workflows.yaml."
  }
};

const SCENARIOS = {
  1: { title: "Collection Dashboard Mismatch", description: "The collection dashboard is showing incorrect numbers.", role: "requester", actor: "ops_neha" },
  2: { title: "AI Agent Productivity", description: "We need AI to improve agent productivity.", role: "requester", actor: "pm_riya" },
  3: { title: "7 PM Outbound Calling Block", description: "The system is not allowing agents to call customers after 7 PM. Please fix this.", role: "requester", actor: "ops_vikram" },
  4: { title: "Report Download Feature", description: "We need an option to download reports.", role: "requester", actor: "ops_anita" },
  5: { title: "Reconciliation Net Recovery Bug", description: "Reconciliation net recovery calculation is wrong when pending or reversed payments exist.", role: "requester", actor: "fin_arjun" }
};

function showToast(message, type = "info") {
  const box = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  box.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts
  });
  let data = {};
  try {
    data = await res.json();
  } catch {
    data = { error: "Unexpected non-JSON response from server" };
  }
  if (!res.ok) {
    const msg = data.message || data.error || "Request failed";
    showToast(msg, res.status === 403 ? "warn" : "error");
    throw new Error(msg);
  }
  return data;
}

function setBusy(btn, busy, label) {
  if (!btn) return;
  if (busy) {
    btn.dataset.origText = btn.textContent;
    btn.textContent = label;
    btn.disabled = true;
  } else {
    btn.textContent = btn.dataset.origText || btn.textContent;
    btn.disabled = false;
  }
}

function actorPayload() {
  return {
    actor_id: document.getElementById("actorId").value.trim() || "user_1",
    actor_role: document.getElementById("actorRole").value
  };
}

function updateRoleBanner() {
  const role = document.getElementById("actorRole").value;
  const info = ROLE_INFO[role] || ROLE_INFO.requester;
  document.getElementById("roleBanner").innerHTML = `
    <span><span class="role-pill-tag role-${escapeHtml(role)}">${escapeHtml(role)}</span>${escapeHtml(info.hint)}</span>
    <span class="mono">Tip: Switch roles above to test RBAC approval or stakeholder conflict flows.</span>
  `;
}

function switchTab(tabName) {
  document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
  document.querySelectorAll(".tab-body").forEach(b => b.classList.remove("active"));
  const targetTab = document.querySelector(`.tab[data-tab="${tabName}"]`);
  const targetBody = document.getElementById(`tab-${tabName}`);
  if (targetTab && targetBody) {
    targetTab.classList.add("active");
    targetBody.classList.add("active");
  }
  if (tabName === "kb") loadKbAndWorkflow();
}

async function loadHealthAndCases() {
  try {
    const [health, caseRes] = await Promise.all([api("/api/health"), api("/api/cases")]);
    const badge = document.getElementById("providerBadge");
    badge.textContent = health.llm_provider === "local" ? "Local Engine" : `Live: ${health.llm_provider}`;
    badge.className = `badge ${health.llm_provider === "local" ? "" : "live"}`;
    document.getElementById("healthDot").classList.remove("offline");
    document.getElementById("failureMode").value = health.failure_mode;
    allCases = caseRes.cases || [];
    document.getElementById("caseCount").textContent = allCases.length;
    renderCaseList();
  } catch {
    document.getElementById("healthDot").classList.add("offline");
  }
}

function statusDotClass(status) {
  if (["CLOSED", "IN_EXECUTION", "VERIFYING"].includes(status)) return "ok";
  if (["BLOCKED_ON_CONFLICT", "ESCALATED", "REOPENED"].includes(status)) return "danger";
  return "warn";
}

function renderCaseList() {
  const q = (document.getElementById("caseSearchInput").value || "").trim().toLowerCase();
  const filtered = allCases.filter(c =>
    !q ||
    c.title.toLowerCase().includes(q) ||
    (c.status || "").toLowerCase().includes(q) ||
    (c.classification || "").toLowerCase().includes(q)
  );
  const list = document.getElementById("caseList");
  list.innerHTML = filtered.map(c => `
    <div class="case-item ${c.id === currentCaseId ? "active" : ""}" onclick="selectCase('${c.id}')">
      <div class="title"><span class="case-dot ${statusDotClass(c.status)}"></span>${escapeHtml(c.title)}</div>
      <div class="sub">
        <span>${formatStatus(c.status)}</span>
        <span>${c.classification || "pending"} · $${Number(c.total_cost_usd || 0).toFixed(4)}</span>
      </div>
    </div>
  `).join("") || "<p class='mono'>No matching cases.</p>";
}

function formatStatus(status) {
  return (status || "").replace(/_/g, " ");
}

function renderMarkdownLite(raw) {
  let s = escapeHtml(raw || "");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\n/g, "<br/>");
  return s;
}

function renderDiff(diffText) {
  if (!diffText) return "<p class='mono'>No diff recorded.</p>";
  return `<div class="diff-box">${diffText.split("\n").map(line => {
    let cls = "diff-line";
    if (line.startsWith("+") && !line.startsWith("+++")) cls += " diff-add";
    else if (line.startsWith("-") && !line.startsWith("---")) cls += " diff-del";
    else if (line.startsWith("@@") || line.startsWith("diff ") || line.startsWith("index ")) cls += " diff-hunk";
    return `<span class="${cls}">${escapeHtml(line)}</span>`;
  }).join("")}</div>`;
}

async function selectCase(caseId) {
  currentCaseId = caseId;
  selectedPrdVersion = null;
  currentBundle = await api(`/api/cases/${caseId}`);
  renderBundle(currentBundle);
  renderCaseList();
}

function renderNextBanner(b) {
  const banner = document.getElementById("nextActionBanner");
  const c = b.case;
  let cls = "";
  let html = "";

  if (c.status === "CLARIFYING") {
    cls = "warn";
    html = `<span><strong>Clarification Needed:</strong> Waiting on <code>${escapeHtml(c.waiting_on_role || "requester")}</code> to answer open questions below.</span>`;
  } else if (c.status === "BLOCKED_ON_CONFLICT") {
    cls = "danger";
    html = `<span><strong>Stakeholder Conflict Detected:</strong> Locked agreements preserved. Switch to <code>PM</code> or <code>Compliance Admin</code> to resolve.</span><button class="btn sm danger" onclick="switchTab('prd')">Review Conflict</button>`;
  } else if (c.status === "AWAITING_REVIEW") {
    cls = "warn";
    html = `<span><strong>PR Ready for Engineering Review:</strong> Switch to <code>Engineer</code> role to inspect diff/tests and merge.</span><button class="btn sm primary" onclick="switchTab('eng')">Inspect PR</button>`;
  } else if (c.status === "AWAITING_APPROVAL") {
    cls = "warn";
    html = `<span><strong>PRD Ready for Sign-off:</strong> Switch to <code>PM</code> role to review locked decisions and approve.</span><button class="btn sm primary" onclick="switchTab('prd')">Review PRD</button>`;
  } else if (c.status === "VERIFYING") {
    cls = "ok";
    html = `<span><strong>Fix Delivered:</strong> Automated checks ran. Confirm below as <code>Requester</code> if resolved or reopen if broken.</span>`;
  } else if (c.status === "ESCALATED") {
    cls = "danger";
    html = `<span><strong>Escalated to Engineering:</strong> Automated resolution stopped safely and attached an investigation dossier.</span><button class="btn sm secondary" onclick="switchTab('eng')">View Dossier</button>`;
  } else if (c.status === "CLOSED") {
    cls = "ok";
    html = `<span><strong>Closed:</strong> Case resolved and verified with complete audit trail.</span>`;
  } else {
    banner.classList.add("hidden");
    return;
  }
  banner.className = `next-banner ${cls}`;
  banner.innerHTML = html;
}

function renderQuickSuggestions(b) {
  const box = document.getElementById("quickSuggestions");
  const c = b.case;
  const desc = (c.description || "").toLowerCase();
  const suggestions = [];

  if (c.status === "CLARIFYING" && desc.includes("collection")) {
    suggestions.push({
      label: "Reply with settled ledger details",
      thread: "requester",
      text: "Today's total on 2026-12-13 is 21,700 instead of 8,200 settled UPI payments."
    });
  } else if (c.status === "CLARIFYING" && desc.includes("productivity")) {
    suggestions.push({
      label: "Provide wrap-up time bottleneck",
      thread: "requester",
      text: "Agents spend 4 minutes after every call writing disposition notes; we want to cut post-call wrap-up time and AHT."
    });
  } else if (c.status === "CLARIFYING" && desc.includes("report")) {
    suggestions.push({
      label: "Clarify masked CSV scope",
      thread: "requester",
      text: "Daily settled CSV report should keep customer phones masked for ops managers."
    });
  } else if (c.status === "AWAITING_APPROVAL" && (desc.includes("report") || b.agreed_decisions.length)) {
    suggestions.push({
      label: "Simulate contradictory stakeholder claim",
      thread: "stakeholder",
      text: "All agents should download unmasked raw phone and PAN numbers in CSV without masking."
    });
  }

  if (!suggestions.length) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = `<span class="mono">Quick reply:</span> ` + suggestions.map((s, idx) =>
    `<button class="suggest-chip" onclick="applySuggestion(${idx})">${escapeHtml(s.label)}</button>`
  ).join("");
  box._items = suggestions;
}

function applySuggestion(idx) {
  const items = document.getElementById("quickSuggestions")._items || [];
  const item = items[idx];
  if (!item) return;
  document.getElementById("threadType").value = item.thread;
  document.getElementById("replyInput").value = item.text;
  document.getElementById("replyInput").focus();
}

function renderBundle(b) {
  document.getElementById("emptyState").classList.add("hidden");
  document.getElementById("caseDetail").classList.remove("hidden");
  const c = b.case;
  const idBtn = document.getElementById("copyCaseIdBtn");
  idBtn.textContent = c.id;
  idBtn.onclick = () => {
    navigator.clipboard?.writeText(c.id);
    showToast(`Copied ${c.id}`, "info");
  };

  const st = document.getElementById("detailStatus");
  st.textContent = formatStatus(c.status);
  st.className = `status-pill ${c.status}`;
  document.getElementById("detailClass").textContent = c.classification
    ? `${formatStatus(c.classification)} (${Math.round((c.classification_confidence || 0) * 100)}%)`
    : "analyzing...";
  document.getElementById("detailMetrics").textContent = `${c.total_tokens} tok · $${Number(c.total_cost_usd).toFixed(4)} · ${c.total_latency_ms}ms`;
  document.getElementById("detailTitle").textContent = c.title;

  const valBox = document.getElementById("validationActions");
  if (c.status === "VERIFYING") valBox.classList.remove("hidden");
  else valBox.classList.add("hidden");

  renderNextBanner(b);

  // Tab counts
  document.getElementById("badge-chat").textContent = b.messages.length || "";
  const openConflicts = b.conflicts.filter(x => x.status === "OPEN").length;
  const prdBadge = document.getElementById("badge-prd");
  prdBadge.textContent = openConflicts ? `${openConflicts} conflict` : (b.latest_prd ? `v${b.latest_prd.version}` : "");
  prdBadge.className = `tab-badge ${openConflicts ? "alert" : ""}`;
  document.getElementById("badge-eng").textContent = (b.pull_requests.length + b.tickets.length) || "";
  document.getElementById("badge-trace").textContent = b.audit_events.length || "";

  // Context strip (human-readable chips)
  const ctx = b.context || {};
  const factEntries = Object.entries(ctx.known_facts || {});
  const factsHtml = factEntries.length
    ? factEntries.map(([k, v]) => `<span class="fact-chip"><strong>${escapeHtml(k)}:</strong> ${escapeHtml(typeof v === "string" ? v : JSON.stringify(v))}</span>`).join("")
    : `<span class="mono">No structured facts extracted yet.</span>`;
  const assumpHtml = (ctx.assumptions_challenged || []).length
    ? `<div class="fact-row"><strong>Assumptions Challenged:</strong> ${ctx.assumptions_challenged.map(a => `<span class="fact-chip warn">${escapeHtml(a)}</span>`).join("")}</div>`
    : "";
  const qsHtml = (ctx.open_questions || []).length
    ? `<div><strong>Open Questions:</strong><ul class="question-list">${ctx.open_questions.map(q => `<li>${escapeHtml(q)}</li>`).join("")}</ul></div>`
    : "";
  document.getElementById("contextStrip").innerHTML = `
    <div class="fact-row"><strong>Known Context:</strong> ${factsHtml}</div>
    ${assumpHtml}
    ${qsHtml}
  `;

  // Messages with colorful role avatars
  const avatarFor = (role) => {
    if (role === "agent_service") return ["ai", "AI"];
    if (role === "pm") return ["pm", "PM"];
    if (role === "engineer") return ["eng", "ENG"];
    if (role === "compliance_admin") return ["comp", "CMP"];
    return ["req", "OPS"];
  };
  const msgBox = document.getElementById("messagesBox");
  msgBox.innerHTML = b.messages.map(m => {
    const [avCls, avLbl] = avatarFor(m.sender_role);
    return `
      <div class="msg ${m.sender_role === "agent_service" ? "agent" : m.thread_type}">
        <div class="msg-meta">
          <span class="sender-wrap">
            <span class="avatar ${avCls}">${avLbl}</span>
            <span>[${escapeHtml(m.thread_type)}] ${escapeHtml(m.sender_id)} · ${escapeHtml(m.sender_role)}</span>
          </span>
          <span>${m.created_at.slice(11, 19)} UTC</span>
        </div>
        <div class="msg-body">${renderMarkdownLite(m.content)}</div>
      </div>
    `;
  }).join("");
  msgBox.scrollTop = msgBox.scrollHeight;
  renderQuickSuggestions(b);

  // PRD, Decisions & Conflicts
  const prdHtml = [];
  if (b.conflicts.length) {
    prdHtml.push(b.conflicts.map(cf => `
      <div class="card conflict">
        <h3>Conflict ${cf.id} — ${cf.status}</h3>
        <div class="conflict-grid">
          <div class="conflict-col locked-col">
            <strong>Locked Agreement (${escapeHtml(cf.existing_owner)})</strong>
            <p>${escapeHtml(cf.existing_position)}</p>
          </div>
          <div class="conflict-col incoming-col">
            <strong>Incoming Claim (${escapeHtml(cf.incoming_owner)} / ${cf.incoming_role})</strong>
            <p>${escapeHtml(cf.incoming_claim)}</p>
          </div>
        </div>
        <p><strong>Impact:</strong> ${escapeHtml(cf.impact_summary)}</p>
        ${cf.status === "OPEN" ? `
          <div class="action-cluster">
            <button class="btn secondary" onclick="resolveConflict('${cf.id}', false)">Keep Locked Decision</button>
            <button class="btn danger" onclick="resolveConflict('${cf.id}', true)">Adopt Incoming (Supersede)</button>
          </div>
        ` : `<p class="mono">Resolved by ${escapeHtml(cf.resolved_by || "")}: ${escapeHtml(cf.resolution_notes || "")}</p>`}
      </div>
    `).join(""));
  }
  if (b.agreed_decisions.length) {
    prdHtml.push(`<div class="card locked"><h3>Agreed Decisions Ledger</h3>${
      b.agreed_decisions.map(d => `<p><span class="status-pill ${d.status === "LOCKED" ? "CLOSED" : "REOPENED"}">${d.status}</span> <strong>${escapeHtml(d.topic)}:</strong> ${escapeHtml(d.statement)} <span class="mono">(${escapeHtml(d.agreed_by)})</span></p>`).join("")
    }</div>`);
  }
  if (b.prd_versions && b.prd_versions.length) {
    const activeV = selectedPrdVersion
      ? b.prd_versions.find(v => v.version === selectedPrdVersion) || b.latest_prd
      : b.latest_prd;
    const secHtml = Object.entries(activeV.sections || {}).map(([key, val]) => {
      const body = Array.isArray(val)
        ? `<ul>${val.map(item => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`
        : `<p style="margin:0;font-size:13px;">${escapeHtml(String(val))}</p>`;
      return `<div class="prd-section"><h4>${escapeHtml(key.replace(/_/g, " "))}</h4>${body}</div>`;
    }).join("");
    prdHtml.push(`
      <div class="card">
        <div class="panel-head" style="margin-bottom:10px;">
          <h3>PRD v${activeV.version} (${formatStatus(activeV.approval_status)})</h3>
          <select onchange="selectedPrdVersion=Number(this.value);renderBundle(currentBundle)">
            ${b.prd_versions.map(v => `<option value="${v.version}" ${v.version === activeV.version ? "selected" : ""}>Version ${v.version}</option>`).join("")}
          </select>
        </div>
        <div class="prd-grid">${secHtml}</div>
      </div>
    `);
  }
  if (b.approvals.length) {
    prdHtml.push(b.approvals.map(a => `
      <div class="card">
        <div class="panel-head">
          <span><strong>Approval ${a.id}</strong> (${a.artifact_type} · requires <code>${a.target_role}</code>)</span>
          <span class="status-pill ${a.status === "APPROVED" ? "CLOSED" : a.status === "REJECTED" ? "ESCALATED" : "AWAITING_APPROVAL"}">${a.status}</span>
        </div>
        ${a.status === "PENDING" ? `
          <div class="action-cluster" style="margin-top:10px;">
            <button class="btn primary" onclick="decideApproval('${a.id}', true)">Approve as Active Role</button>
            <button class="btn danger" onclick="decideApproval('${a.id}', false)">Request Changes</button>
          </div>` : ""}
      </div>
    `).join(""));
  }
  document.getElementById("tab-prd").innerHTML = prdHtml.join("") || "<div class='card'>No PRD, locked decisions, or conflicts recorded for this case yet.</div>";

  // Engineering PRs, Tickets & Feedback
  const engHtml = [];
  if (b.pull_requests.length) {
    engHtml.push(b.pull_requests.map(pr => `
      <div class="card">
        <div class="panel-head">
          <h3>${pr.id}: ${escapeHtml(pr.title)}</h3>
          <span class="status-pill ${pr.status === "MERGED" ? "CLOSED" : pr.status === "REJECTED" ? "ESCALATED" : "AWAITING_REVIEW"}">${pr.status}</span>
        </div>
        <p class="mono">Branch: ${escapeHtml(pr.branch_name)} · Pytest Passed: ${pr.tests_passed ? "YES" : "NO"}</p>
        <p><strong>Root Cause:</strong> ${escapeHtml(pr.root_cause)}</p>
        ${renderDiff(pr.diff_text)}
        <details style="margin-top:8px;">
          <summary class="mono" style="cursor:pointer;">Test Execution Output</summary>
          <pre>${escapeHtml(pr.test_summary)}</pre>
        </details>
        ${pr.status === "AWAITING_REVIEW" ? `
          <div class="action-cluster" style="margin-top:10px;">
            <button class="btn ok" onclick="reviewPR('${pr.id}', true)">Approve &amp; Merge PR</button>
            <button class="btn danger" onclick="reviewPR('${pr.id}', false)">Reject PR</button>
          </div>` : ""}
      </div>
    `).join(""));
  }
  if (b.tickets.length) {
    engHtml.push(b.tickets.map(t => `
      <div class="card">
        <div class="panel-head">
          <h3>${t.id}: ${escapeHtml(t.title)}</h3>
          <span class="status-pill ${t.status === "DONE" ? "CLOSED" : t.status === "BLOCKED" ? "ESCALATED" : "CLARIFYING"}">${t.status}</span>
        </div>
        <p>${escapeHtml(t.description)}</p>
        ${(t.acceptance_criteria || []).length ? `<strong>Acceptance Criteria:</strong><ul>${t.acceptance_criteria.map(ac => `<li>${escapeHtml(ac)}</li>`).join("")}</ul>` : ""}
        ${Object.keys(t.investigation_dossier || {}).length ? `<details><summary class="mono" style="cursor:pointer;">Investigation Dossier</summary><pre>${escapeHtml(JSON.stringify(t.investigation_dossier, null, 2))}</pre></details>` : ""}
        ${t.status !== "DONE" ? `<button class="btn primary sm" style="margin-top:8px;" onclick="completeTicket('${t.id}')">Mark Ticket Done</button>` : ""}
      </div>
    `).join(""));
  }
  engHtml.push(`
    <div class="card">
      <h3>Record Human Correction (Continuous Learning)</h3>
      <div style="display:flex;flex-direction:column;gap:8px;">
        <input id="fbAction" placeholder="What did the agent get wrong? (e.g., Treated 7 PM restriction as a bug)" />
        <input id="fbCorrection" placeholder="What should it have done? (e.g., Check RULE-COMP-001 first)" />
        <input id="fbReason" placeholder="Reasoning / policy reference" />
        <div><button class="btn secondary" onclick="submitFeedback()">Save Lesson to Knowledge Base</button></div>
      </div>
      ${b.feedback.map(f => `<p class="mono" style="margin-top:8px;">Saved ${f.id}: ${escapeHtml(f.human_correction)}</p>`).join("")}
    </div>
  `);
  document.getElementById("tab-eng").innerHTML = engHtml.join("");

  // Classification History & Audit Trace Table
  const traceHtml = [
    `<div class="card"><h3>Classification &amp; Reclassification History</h3>${
      b.classification_history.map(h => `
        <div style="padding:8px 0;border-bottom:1px solid var(--border);">
          <strong>${h.previous_label || "initial"} → ${h.new_label}</strong>
          <span class="badge">${Math.round(h.confidence * 100)}% confidence</span>
          <p style="margin:4px 0;">${escapeHtml(h.rationale)}</p>
          <div class="fact-row">${(h.evidence_refs || []).map(r => `<span class="fact-chip">${escapeHtml(r)}</span>`).join("")}</div>
        </div>
      `).join("") || "<p class='mono'>No classification recorded yet.</p>"
    }</div>`,
    `<div class="card"><h3>Follow-up Nudges (${b.followups.length})</h3>${
      b.followups.map(n => `<p class="mono">[${n.target_role}] ${escapeHtml(n.message)}</p>`).join("") || "<p class='mono'>No automated follow-ups emitted yet.</p>"
    }</div>`,
    `<div class="card"><h3>Execution &amp; Audit Timeline (${b.audit_events.length} events)</h3>
      <div style="overflow-x:auto;">
        <table class="audit-table">
          <thead><tr><th>Time</th><th>Event</th><th>Tool</th><th>Tier</th><th>Latency</th><th>Summary</th></tr></thead>
          <tbody>
            ${b.audit_events.map(e => `
              <tr>
                <td class="mono">${e.created_at.slice(11, 19)}</td>
                <td><strong>${escapeHtml(e.event_type)}</strong></td>
                <td class="mono">${escapeHtml(e.tool_name || "-")}</td>
                <td class="mono">${escapeHtml(e.model_tier || "-")}</td>
                <td class="mono">${e.latency_ms}ms</td>
                <td class="mono">${escapeHtml(JSON.stringify(e.payload).slice(0, 180))}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    </div>`
  ];
  document.getElementById("tab-trace").innerHTML = traceHtml.join("");
}

async function loadKbAndWorkflow() {
  const [kbRes, wfRes] = await Promise.all([api("/api/knowledge?include_deprecated=true"), api("/api/config/workflows")]);
  document.getElementById("tab-kb").innerHTML = `
    <div class="card">
      <div class="panel-head" style="margin-bottom:8px;">
        <h3>Tiered Knowledge Base (${kbRes.results.length} items)</h3>
        <input id="kbSearchInput" placeholder="Search knowledge..." style="width:240px;" oninput="filterKbItems(this.value)" />
      </div>
      <div id="kbItemsContainer">
        ${renderKbCards(kbRes.results)}
      </div>
    </div>
    <div class="card">
      <h3>Live Declarative Workflow Config (workflows.yaml)</h3>
      <p class="mono">Editable by <code>compliance_admin</code>. Changes apply immediately on save.</p>
      <textarea id="wfYamlEditor" rows="15" style="width:100%;font-family:monospace;">${escapeHtml(wfRes.yaml)}</textarea>
      <button class="btn primary" onclick="saveWorkflows()" style="margin-top:8px;">Save Workflow YAML</button>
    </div>
  `;
  document.getElementById("kbItemsContainer")._items = kbRes.results;
}

function renderKbCards(items) {
  return items.map(k => `
    <div style="padding:8px 0;border-bottom:1px solid var(--border);">
      <span class="badge">Tier ${k.authority_tier} · ${k.kind} · ${k.status}</span>
      <strong style="margin-left:6px;">${escapeHtml(k.id)} — ${escapeHtml(k.title)}</strong>
      <p style="margin:4px 0 0;color:var(--muted);font-size:13px;">${escapeHtml(k.content)}</p>
    </div>
  `).join("") || "<p class='mono'>No matching knowledge items.</p>";
}

function filterKbItems(query) {
  const box = document.getElementById("kbItemsContainer");
  const q = query.trim().toLowerCase();
  const filtered = (box._items || []).filter(k =>
    !q || k.title.toLowerCase().includes(q) || k.content.toLowerCase().includes(q) || k.domain.toLowerCase().includes(q)
  );
  box.innerHTML = renderKbCards(filtered);
}

async function saveWorkflows() {
  const yamlText = document.getElementById("wfYamlEditor").value;
  await api("/api/config/workflows", { method: "PUT", body: JSON.stringify({ ...actorPayload(), yaml: yamlText }) });
  showToast("workflows.yaml updated live", "ok");
}

async function resolveConflict(conflictId, adoptIncoming) {
  const bundle = await api(`/api/cases/${currentCaseId}/conflicts/${conflictId}/resolve`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), adopt_incoming: adoptIncoming, notes: "Resolved via UI" })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
  showToast("Conflict resolved", "ok");
}

async function decideApproval(approvalId, approved) {
  const bundle = await api(`/api/cases/${currentCaseId}/approvals/${approvalId}`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), approved, notes: approved ? "Approved in UI" : "Changes requested" })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
  showToast(approved ? "PRD approved and ticket created" : "Changes requested", "ok");
}

async function reviewPR(prId, merge) {
  const bundle = await api(`/api/cases/${currentCaseId}/prs/${prId}/review`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), merge })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
  showToast(merge ? "PR merged — awaiting requester confirmation" : "PR rejected & case reopened", "info");
}

async function completeTicket(ticketId) {
  const bundle = await api(`/api/cases/${currentCaseId}/tickets/${ticketId}/complete`, {
    method: "POST",
    body: JSON.stringify(actorPayload())
  });
  renderBundle(bundle);
  await loadHealthAndCases();
  showToast("Ticket completed — moved to verification", "ok");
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
  showToast("Feedback promoted to knowledge base", "ok");
}

function escapeHtml(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

// Event bindings
document.getElementById("actorRole").onchange = (e) => {
  const info = ROLE_INFO[e.target.value];
  if (info) document.getElementById("actorId").value = info.defaultId;
  updateRoleBanner();
};

document.getElementById("caseSearchInput").oninput = renderCaseList;

document.getElementById("createCaseBtn").onclick = async () => {
  const btn = document.getElementById("createCaseBtn");
  const title = document.getElementById("newTitle").value.trim();
  const description = document.getElementById("newDesc").value.trim();
  if (!description) return showToast("Please describe the issue or request first.", "warn");
  setBusy(btn, true, "Analyzing & Running Tools...");
  try {
    const bundle = await api("/api/cases", {
      method: "POST",
      body: JSON.stringify({ ...actorPayload(), title, description })
    });
    document.getElementById("newTitle").value = "";
    document.getElementById("newDesc").value = "";
    currentCaseId = bundle.case.id;
    renderBundle(bundle);
    await loadHealthAndCases();
    showToast(`Case ${bundle.case.id} created`, "ok");
  } finally {
    setBusy(btn, false);
  }
};

document.querySelectorAll(".chip[data-scenario]").forEach(btn => {
  btn.onclick = async () => {
    const s = SCENARIOS[btn.dataset.scenario];
    document.getElementById("actorRole").value = s.role;
    document.getElementById("actorId").value = s.actor;
    updateRoleBanner();
    setBusy(btn, true, "Running...");
    try {
      const bundle = await api("/api/cases", {
        method: "POST",
        body: JSON.stringify({ actor_id: s.actor, actor_role: s.role, title: s.title, description: s.description })
      });
      currentCaseId = bundle.case.id;
      renderBundle(bundle);
      await loadHealthAndCases();
      switchTab("chat");
    } finally {
      setBusy(btn, false);
    }
  };
});

async function sendReply() {
  const input = document.getElementById("replyInput");
  const btn = document.getElementById("sendReplyBtn");
  const content = input.value.trim();
  if (!content || !currentCaseId) return;

  const msgBox = document.getElementById("messagesBox");
  const thinking = document.createElement("div");
  thinking.className = "msg agent thinking";
  thinking.textContent = "Agent is thinking and checking tools...";
  msgBox.appendChild(thinking);
  msgBox.scrollTop = msgBox.scrollHeight;

  setBusy(btn, true, "Sending...");
  try {
    const bundle = await api(`/api/cases/${currentCaseId}/messages`, {
      method: "POST",
      body: JSON.stringify({
        ...actorPayload(),
        thread_type: document.getElementById("threadType").value,
        content
      })
    });
    input.value = "";
    renderBundle(bundle);
    await loadHealthAndCases();
  } finally {
    thinking.remove();
    setBusy(btn, false);
  }
}

document.getElementById("sendReplyBtn").onclick = sendReply;
document.getElementById("replyInput").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendReply();
  }
};

document.getElementById("confirmFixBtn").onclick = async () => {
  const bundle = await api(`/api/cases/${currentCaseId}/validate`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), resolved: true, notes: "Verified fixed" })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
  showToast("Issue confirmed resolved and closed", "ok");
};

document.getElementById("reopenFixBtn").onclick = async () => {
  const bundle = await api(`/api/cases/${currentCaseId}/validate`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), resolved: false, notes: "Issue still reproducing" })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
  showToast("Case reopened for further investigation", "warn");
};

document.getElementById("failureMode").onchange = async (e) => {
  await api("/api/failure-injection", { method: "POST", body: JSON.stringify({ mode: e.target.value }) });
  showToast(`Fault simulation set to '${e.target.value}'`, "info");
};

document.getElementById("followupBtn").onclick = async () => {
  const res = await api("/api/followups/sweep", { method: "POST", body: "{}" });
  showToast(`Follow-up sweep emitted ${res.count} nudges`, "info");
  if (currentCaseId) await selectCase(currentCaseId);
};

document.getElementById("evalBtn").onclick = async () => {
  const btn = document.getElementById("evalBtn");
  const box = document.getElementById("evalOutput");
  box.classList.remove("hidden");
  box.innerHTML = "<p>Running 12-case AI Evaluation Suite...</p>";
  setBusy(btn, true, "Running Evals...");
  try {
    const r = await api("/api/evals/run", { method: "POST", body: "{}" });
    box.innerHTML = `
      <div class="panel-head">
        <h3>AI Evaluation Results</h3>
        <button class="btn secondary sm" onclick="document.getElementById('evalOutput').classList.add('hidden')">Close</button>
      </div>
      <div class="kpi-row">
        <div class="kpi-card"><span>Pass Rate</span><strong>${r.passed}/${r.total} (${Math.round(r.pass_rate * 100)}%)</strong></div>
        <div class="kpi-card"><span>Total Tokens</span><strong>${r.total_tokens}</strong></div>
        <div class="kpi-card"><span>Total Cost</span><strong>$${Number(r.total_cost_usd).toFixed(4)}</strong></div>
        <div class="kpi-card"><span>Avg Latency</span><strong>${r.avg_latency_ms}ms</strong></div>
      </div>
      <div style="overflow-x:auto;">
        <table class="audit-table">
          <thead><tr><th>ID</th><th>Case</th><th>Status</th><th>Tokens</th><th>Latency</th><th>Summary</th></tr></thead>
          <tbody>
            ${r.results.map(item => `
              <tr>
                <td class="mono">${item.id}</td>
                <td>${escapeHtml(item.name)}</td>
                <td><span class="status-pill ${item.passed ? "CLOSED" : "ESCALATED"}">${item.passed ? "PASS" : "FAIL"}</span></td>
                <td class="mono">${item.tokens}</td>
                <td class="mono">${item.latency_ms}ms</td>
                <td>${escapeHtml(item.detail)}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
    showToast(`Evals complete: ${r.passed}/${r.total} passed`, r.failed ? "warn" : "ok");
  } finally {
    setBusy(btn, false);
  }
};

document.getElementById("refreshCasesBtn").onclick = loadHealthAndCases;

document.getElementById("themeToggleBtn").onclick = () => {
  document.body.classList.toggle("light-theme");
  localStorage.setItem("opsflow_theme", document.body.classList.contains("light-theme") ? "light" : "dark");
};
if (localStorage.getItem("opsflow_theme") === "light") {
  document.body.classList.add("light-theme");
}

document.querySelectorAll(".tab").forEach(tab => {
  tab.onclick = () => switchTab(tab.dataset.tab);
});

updateRoleBanner();
loadHealthAndCases();
loadKbAndWorkflow();
