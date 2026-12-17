/*
 * web/static/app.js — Simple, Interactive & Clear Control Plane Client
 *
 * WHAT: Provides a calm, user-friendly flow for raising and tracking concerns:
 *       - Clean Home View ("What concern can we help you with?")
 *       - Visual 5-step progress stepper & plain-English status summary
 *       - Guided quick replies & inline verification confirmation
 *       - Progressive disclosure "Admin & Demo Mode" toggle for role switching,
 *         fault simulation, audit timeline, workflow YAML editing, and evals
 */

let currentCaseId = null;
let currentBundle = null;
let allCases = [];
let selectedPrdVersion = null;
let selectedChangeFilter = "all";
let adminMode = false;
let API_BASE = "";

async function detectApiBase() {
  const candidates = [];
  if (window.location.protocol !== "file:") {
    candidates.push("");
  }
  const isLocal = window.location.protocol === "file:" || ["127.0.0.1", "localhost"].includes(window.location.hostname);
  if (isLocal) {
    candidates.push("http://127.0.0.1:5050", "http://localhost:5050");
  }

  for (const base of candidates) {
    try {
      const res = await fetch(`${base}/api/health`, { headers: { "Content-Type": "application/json" } });
      if (res.ok) {
        const health = await res.json();
        if (health && health.status === "ok") {
          API_BASE = base;
          return health;
        }
      }
    } catch {
      // Try next candidate origin
    }
  }
  throw new Error("Backend API is unreachable");
}

const ROLE_INFO = {
  requester: { defaultId: "ops_neha", hint: "Can submit concerns, reply to questions, and confirm/reopen fixes." },
  pm: { defaultId: "pm_riya", hint: "Can approve PRDs and resolve requirement conflicts." },
  engineer: { defaultId: "eng_raj", hint: "Can review & merge sandbox PRs and mark tickets done." },
  compliance_admin: { defaultId: "comp_admin", hint: "Can resolve compliance conflicts and edit workflows.yaml." }
};

const EXAMPLES = {
  1: { title: "Collection Dashboard Mismatch", description: "The collection dashboard is showing incorrect numbers." },
  2: { title: "AI Agent Productivity", description: "We need AI to improve agent productivity." },
  3: { title: "7 PM Outbound Calling Block", description: "The system is not allowing agents to call customers after 7 PM. Please fix this." },
  4: { title: "Report Download Feature", description: "We need an option to download reports." },
  5: { title: "Reconciliation Net Recovery Bug", description: "Reconciliation net recovery calculation is wrong when pending or reversed payments exist." }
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
  const fullUrl = url.startsWith("http") ? url : `${API_BASE}${url}`;
  let res;
  try {
    res = await fetch(fullUrl, {
      headers: { "Content-Type": "application/json" },
      ...opts
    });
  } catch (err) {
    showToast("Cannot reach backend API — start server with python3 app.py", "error");
    throw err;
  }
  let data = {};
  try {
    data = await res.json();
  } catch {
    data = { error: "Unexpected response from server" };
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
    actor_id: document.getElementById("actorId").value.trim() || "ops_neha",
    actor_role: document.getElementById("actorRole").value
  };
}

function setAdminMode(enabled) {
  adminMode = enabled;
  localStorage.setItem("opsflow_admin_mode", enabled ? "1" : "0");
  const btn = document.getElementById("modeToggleBtn");
  btn.textContent = enabled ? "Admin & Demo Tools: On" : "Admin & Demo Tools: Off";
  btn.classList.toggle("active-mode", enabled);
  document.getElementById("adminToolbar").classList.toggle("hidden", !enabled);
  document.querySelectorAll(".admin-only").forEach(el => el.classList.toggle("hidden", !enabled));
  if (!enabled) {
    const activeTab = document.querySelector(".tab.active")?.dataset.tab;
    if (activeTab === "trace" || activeTab === "kb") switchTab("chat");
  }
  updateRoleHint();
  if (currentBundle) renderBundle(currentBundle);
}

function updateRoleHint() {
  const role = document.getElementById("actorRole").value;
  document.getElementById("roleHintText").textContent = (ROLE_INFO[role] || ROLE_INFO.requester).hint;
}

function showHome() {
  currentCaseId = null;
  currentBundle = null;
  document.getElementById("caseDetail").classList.add("hidden");
  document.getElementById("homeView").classList.remove("hidden");
  renderCaseList();
  document.getElementById("newDesc").focus();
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
  const badge = document.getElementById("providerBadge");
  const offlineBanner = document.getElementById("offlineBanner");
  try {
    const health = await detectApiBase();
    const caseRes = await api("/api/cases");
    badge.textContent = health.llm_provider === "local" ? "Offline Engine" : `AI: ${health.llm_provider}`;
    badge.className = `badge ${health.llm_provider === "local" ? "" : "live"}`;
    document.getElementById("healthDot").classList.remove("offline");
    offlineBanner.classList.add("hidden");
    document.getElementById("failureMode").value = health.failure_mode;
    allCases = caseRes.cases || [];
    document.getElementById("caseCount").textContent = allCases.length;
    renderCaseList();
  } catch {
    badge.textContent = "Backend Offline";
    badge.className = "badge";
    document.getElementById("healthDot").classList.add("offline");
    offlineBanner.classList.remove("hidden");
    renderCaseList();
  }
}

function statusDotClass(status) {
  if (["CLOSED", "IN_EXECUTION", "VERIFYING"].includes(status)) return "ok";
  if (["BLOCKED_ON_CONFLICT", "ESCALATED", "REOPENED"].includes(status)) return "danger";
  return "warn";
}

function friendlyStatus(status) {
  const map = {
    INTAKE: "Received",
    CLARIFYING: "Needs Your Reply",
    INVESTIGATING: "Checking System",
    SPECIFYING: "Drafting Plan",
    BLOCKED_ON_CONFLICT: "Needs Alignment",
    AWAITING_REVIEW: "Awaiting Eng Review",
    AWAITING_APPROVAL: "Awaiting PM Approval",
    IN_EXECUTION: "In Progress",
    VERIFYING: "Ready to Confirm",
    REOPENED: "Reopened",
    DUPLICATE_LINKED: "Linked to Existing",
    ESCALATED: "Sent to Engineer",
    CLOSED: "Resolved & Closed"
  };
  return map[status] || (status || "").replace(/_/g, " ");
}

function renderCaseList() {
  const q = (document.getElementById("caseSearchInput").value || "").trim().toLowerCase();
  const filtered = allCases.filter(c =>
    !q ||
    c.title.toLowerCase().includes(q) ||
    friendlyStatus(c.status).toLowerCase().includes(q) ||
    (c.classification || "").toLowerCase().includes(q)
  );
  const list = document.getElementById("caseList");
  list.innerHTML = filtered.map(c => `
    <div class="case-item ${c.id === currentCaseId ? "active" : ""}" onclick="selectCase('${c.id}')">
      <div class="title"><span class="case-dot ${statusDotClass(c.status)}"></span>${escapeHtml(c.title)}</div>
      <div class="sub">
        <span>${friendlyStatus(c.status)}</span>
        <span>${(c.classification || "analyzing").replace(/_/g, " ")}</span>
      </div>
    </div>
  `).join("") || "<p class='mono'>No concerns yet — submit one on the right!</p>";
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

function renderStepper(status) {
  const stages = [
    { num: 1, label: "Received" },
    { num: 2, label: "Clarify & Check" },
    { num: 3, label: "Fix or Plan" },
    { num: 4, label: "Review & Verify" },
    { num: 5, label: "Closed" }
  ];
  let activeStep = 1;
  let isBlocked = false;
  if (status === "CLARIFYING") activeStep = 2;
  else if (["INVESTIGATING", "SPECIFYING", "IN_EXECUTION"].includes(status)) activeStep = 3;
  else if (["AWAITING_REVIEW", "AWAITING_APPROVAL", "VERIFYING"].includes(status)) activeStep = 4;
  else if (["CLOSED", "DUPLICATE_LINKED"].includes(status)) activeStep = 5;
  else if (["BLOCKED_ON_CONFLICT", "ESCALATED", "REOPENED"].includes(status)) {
    activeStep = 3;
    isBlocked = true;
  }

  document.getElementById("progressStepper").innerHTML = stages.map(st => {
    let cls = "";
    if (st.num < activeStep || (activeStep === 5 && st.num === 5)) cls = "done";
    else if (st.num === activeStep) cls = isBlocked ? "blocked" : "current";
    return `
      <div class="step-node ${cls}">
        <span class="step-num">${cls === "done" ? "✓" : st.num}</span>
        <span class="step-label">${st.label}</span>
      </div>
    `;
  }).join("");
}

function renderNextBanner(b) {
  const banner = document.getElementById("nextActionBanner");
  const c = b.case;
  let cls = "";
  let html = "";

  const adminPrompt = !adminMode
    ? `<button class="btn secondary sm" onclick="setAdminMode(true)">Open Admin Tools to Act</button>`
    : "";

  if (c.status === "CLARIFYING") {
    cls = "warn";
    html = `<span><strong>Your input is needed:</strong> Answer the questions below so we can finish diagnosing or planning this without guessing.</span>`;
  } else if (c.status === "BLOCKED_ON_CONFLICT") {
    cls = "danger";
    html = `<span><strong>Paused due to conflicting requests:</strong> Previously agreed decisions were kept safe. A PM or Compliance Admin needs to pick the final direction.</span>
            <div class="action-cluster">${adminPrompt}<button class="btn sm danger" onclick="switchTab('prd')">View Conflict</button></div>`;
  } else if (c.status === "AWAITING_REVIEW") {
    cls = "warn";
    html = `<span><strong>Fix ready for review:</strong> We verified a patch with automated tests. An Engineer needs to review and merge it.</span>
            <div class="action-cluster">${adminPrompt}<button class="btn sm primary" onclick="switchTab('eng')">View Fix &amp; Diff</button></div>`;
  } else if (c.status === "AWAITING_APPROVAL") {
    cls = "warn";
    html = `<span><strong>Plan ready for sign-off:</strong> A Product Manager needs to review and approve the specification before engineering starts.</span>
            <div class="action-cluster">${adminPrompt}<button class="btn sm primary" onclick="switchTab('prd')">View Plan</button></div>`;
  } else if (c.status === "VERIFYING") {
    cls = "ok";
    html = `<span><strong>Fix delivered!</strong> Please confirm below whether your concern is completely resolved.</span>`;
  } else if (c.status === "ESCALATED") {
    cls = "danger";
    html = `<span><strong>Handed off to an Engineer:</strong> Automated resolution stopped safely and attached full diagnostic evidence so an engineer can take over immediately.</span>
            <button class="btn sm secondary" onclick="switchTab('eng')">See Ticket</button>`;
  } else if (c.status === "DUPLICATE_LINKED") {
    cls = "ok";
    html = `<span><strong>Linked to an existing concern:</strong> Updates on the primary case will apply here automatically.</span>`;
  } else if (c.status === "CLOSED") {
    cls = "ok";
    html = `<span><strong>All set — Closed:</strong> This concern is verified and complete.</span>`;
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
      label: "Sample answer: Today's total is 21,700 vs 8,200 settled",
      thread: "requester",
      text: "Today's total on 2026-12-13 is 21,700 instead of 8,200 settled UPI payments."
    });
  } else if (c.status === "CLARIFYING" && desc.includes("productivity")) {
    suggestions.push({
      label: "Sample answer: Agents spend 4 mins on post-call notes",
      thread: "requester",
      text: "Agents spend 4 minutes after every call writing disposition notes; we want to cut post-call wrap-up time and AHT."
    });
  } else if (c.status === "CLARIFYING" && desc.includes("report")) {
    suggestions.push({
      label: "Sample answer: Keep customer phones masked for ops",
      thread: "requester",
      text: "Daily settled CSV report should keep customer phones masked for ops managers."
    });
  } else if (c.status === "AWAITING_APPROVAL" && adminMode && (desc.includes("report") || b.agreed_decisions.length)) {
    suggestions.push({
      label: "Test conflict: Demand unmasked raw phone & PAN CSV",
      thread: "stakeholder",
      text: "All agents should download unmasked raw phone and PAN numbers in CSV without masking."
    });
  }

  if (!suggestions.length) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = `<span class="mono">Helpful quick reply:</span> ` + suggestions.map((s, idx) =>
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
  document.getElementById("homeView").classList.add("hidden");
  document.getElementById("caseDetail").classList.remove("hidden");
  const c = b.case;
  const idBtn = document.getElementById("copyCaseIdBtn");
  idBtn.textContent = c.id;
  idBtn.onclick = () => {
    navigator.clipboard?.writeText(c.id);
    showToast(`Copied tracking ID ${c.id}`, "info");
  };

  const st = document.getElementById("detailStatus");
  st.textContent = friendlyStatus(c.status);
  st.className = `status-pill ${c.status}`;
  document.getElementById("detailClass").textContent = c.classification
    ? (c.classification || "").replace(/_/g, " ")
    : "analyzing";
  document.getElementById("detailMetrics").textContent = `${c.total_tokens} tok · $${Number(c.total_cost_usd).toFixed(4)} · ${c.total_latency_ms}ms`;
  document.getElementById("detailTitle").textContent = c.title;

  renderStepper(c.status);
  renderNextBanner(b);

  document.getElementById("verifyCard").classList.toggle("hidden", c.status !== "VERIFYING");

  // Tab counts
  document.getElementById("badge-chat").textContent = b.messages.length || "";
  document.getElementById("badge-changes").textContent = (b.changes || []).length || "";
  const openConflicts = b.conflicts.filter(x => x.status === "OPEN").length;
  const prdBadge = document.getElementById("badge-prd");
  prdBadge.textContent = openConflicts ? `${openConflicts} conflict` : (b.latest_prd ? `v${b.latest_prd.version}` : "");
  prdBadge.className = `tab-badge ${openConflicts ? "alert" : ""}`;
  document.getElementById("badge-eng").textContent = (b.pull_requests.length + b.tickets.length) || "";
  document.getElementById("badge-trace").textContent = b.audit_events.length || "";

  // Context strip (only show when there are actual extracted facts, questions, or challenged assumptions)
  const ctx = b.context || {};
  const factEntries = Object.entries(ctx.known_facts || {});
  const hasCtx = factEntries.length || (ctx.assumptions_challenged || []).length || (ctx.open_questions || []).length;
  const ctxEl = document.getElementById("contextStrip");
  ctxEl.classList.toggle("hidden", !hasCtx);
  if (hasCtx) {
    const factsHtml = factEntries.length
      ? `<div class="fact-row"><strong>Understood so far:</strong> ${factEntries.map(([k, v]) => `<span class="fact-chip"><strong>${escapeHtml(k.replace(/_/g, " "))}:</strong> ${escapeHtml(typeof v === "string" ? v : JSON.stringify(v))}</span>`).join("")}</div>`
      : "";
    const assumpHtml = (ctx.assumptions_challenged || []).length
      ? `<div class="fact-row"><strong>Important checks:</strong> ${ctx.assumptions_challenged.map(a => `<span class="fact-chip warn">${escapeHtml(a)}</span>`).join("")}</div>`
      : "";
    const qsHtml = (ctx.open_questions || []).length
      ? `<div><strong>Still need from you:</strong><ul class="question-list">${ctx.open_questions.map(q => `<li>${escapeHtml(q)}</li>`).join("")}</ul></div>`
      : "";
    ctxEl.innerHTML = factsHtml + assumpHtml + qsHtml;
  }

  // Messages
  const avatarFor = (role) => {
    if (role === "agent_service") return ["ai", "AI", "OpsFlow Assistant"];
    if (role === "pm") return ["pm", "PM", "Product Manager"];
    if (role === "engineer") return ["eng", "ENG", "Engineer"];
    if (role === "compliance_admin") return ["comp", "CMP", "Compliance"];
    return ["req", "YOU", "Requester"];
  };
  const msgBox = document.getElementById("messagesBox");
  msgBox.innerHTML = b.messages.map(m => {
    const [avCls, avLbl, roleTitle] = avatarFor(m.sender_role);
    return `
      <div class="msg ${m.sender_role === "agent_service" ? "agent" : m.thread_type}">
        <div class="msg-meta">
          <span class="sender-wrap">
            <span class="avatar ${avCls}">${avLbl}</span>
            <span>${escapeHtml(roleTitle)} (${escapeHtml(m.sender_id)})</span>
          </span>
          <span>${m.created_at.slice(11, 19)} UTC</span>
        </div>
        <div class="msg-body">${renderMarkdownLite(m.content)}</div>
      </div>
    `;
  }).join("");
  msgBox.scrollTop = msgBox.scrollHeight;
  renderQuickSuggestions(b);

  // Plan & Decisions (PRD + Conflicts)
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
            <strong>Conflicting Request (${escapeHtml(cf.incoming_owner)} / ${cf.incoming_role})</strong>
            <p>${escapeHtml(cf.incoming_claim)}</p>
          </div>
        </div>
        <p><strong>Impact:</strong> ${escapeHtml(cf.impact_summary)}</p>
        ${cf.status === "OPEN" ? `
          <div class="action-cluster">
            <button class="btn secondary" onclick="resolveConflict('${cf.id}', false)">Keep Agreed Decision</button>
            <button class="btn danger" onclick="resolveConflict('${cf.id}', true)">Adopt New Request</button>
          </div>
        ` : `<p class="mono">Resolved by ${escapeHtml(cf.resolved_by || "")}: ${escapeHtml(cf.resolution_notes || "")}</p>`}
      </div>
    `).join(""));
  }
  if (b.agreed_decisions.length) {
    prdHtml.push(`<div class="card locked"><h3>Protected Agreements</h3>${
      b.agreed_decisions.map(d => `<p><span class="status-pill ${d.status === "LOCKED" ? "CLOSED" : "REOPENED"}">${d.status}</span> <strong>${escapeHtml(d.topic.replace(/_/g, " "))}:</strong> ${escapeHtml(d.statement)} <span class="mono">(${escapeHtml(d.agreed_by)})</span></p>`).join("")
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
          <h3>Feature Plan (PRD v${activeV.version} · ${friendlyStatus(activeV.approval_status)})</h3>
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
          <span><strong>Sign-off ${a.id}</strong> (requires <code>${a.target_role}</code>)</span>
          <span class="status-pill ${a.status === "APPROVED" ? "CLOSED" : a.status === "REJECTED" ? "ESCALATED" : "AWAITING_APPROVAL"}">${a.status}</span>
        </div>
        ${a.status === "PENDING" ? `
          <div class="action-cluster" style="margin-top:10px;">
            <button class="btn primary" onclick="decideApproval('${a.id}', true)">Approve Plan</button>
            <button class="btn danger" onclick="decideApproval('${a.id}', false)">Request Changes</button>
          </div>` : ""}
      </div>
    `).join(""));
  }
  document.getElementById("tab-prd").innerHTML = prdHtml.join("") || "<div class='card'>No feature plan or requirement conflicts yet.</div>";

  renderChangeHistoryTab(b);

  // Fixes & Tickets
  const engHtml = [];
  if (b.pull_requests.length) {
    engHtml.push(b.pull_requests.map(pr => `
      <div class="card">
        <div class="panel-head">
          <h3>Code Fix ${pr.id}: ${escapeHtml(pr.title)}</h3>
          <span class="status-pill ${pr.status === "MERGED" ? "CLOSED" : pr.status === "REJECTED" ? "ESCALATED" : "AWAITING_REVIEW"}">${friendlyStatus(pr.status)}</span>
        </div>
        <p><strong>What caused the issue:</strong> ${escapeHtml(pr.root_cause)}</p>
        <p class="mono">Automated tests: ${pr.tests_passed ? "Passed ✓" : "Failed"} · Branch: ${escapeHtml(pr.branch_name)}</p>
        <details style="margin-top:8px;">
          <summary class="mono" style="cursor:pointer;">Inspect Code Changes &amp; Test Log</summary>
          <div style="margin-top:8px;">${renderDiff(pr.diff_text)}</div>
          <pre>${escapeHtml(pr.test_summary)}</pre>
        </details>
        ${pr.status === "AWAITING_REVIEW" ? `
          <div class="action-cluster" style="margin-top:10px;">
            <button class="btn ok" onclick="reviewPR('${pr.id}', true)">Approve &amp; Merge Fix</button>
            <button class="btn danger" onclick="reviewPR('${pr.id}', false)">Reject Fix</button>
          </div>` : ""}
      </div>
    `).join(""));
  }
  if (b.tickets.length) {
    engHtml.push(b.tickets.map(t => `
      <div class="card">
        <div class="panel-head">
          <h3>Ticket ${t.id}: ${escapeHtml(t.title)}</h3>
          <span class="status-pill ${t.status === "DONE" ? "CLOSED" : t.status === "BLOCKED" ? "ESCALATED" : "CLARIFYING"}">${t.status}</span>
        </div>
        <p>${escapeHtml(t.description)}</p>
        ${(t.acceptance_criteria || []).length ? `<strong>Acceptance Criteria:</strong><ul>${t.acceptance_criteria.map(ac => `<li>${escapeHtml(ac)}</li>`).join("")}</ul>` : ""}
        ${Object.keys(t.investigation_dossier || {}).length ? `<details><summary class="mono" style="cursor:pointer;">Technical Investigation Details</summary><pre>${escapeHtml(JSON.stringify(t.investigation_dossier, null, 2))}</pre></details>` : ""}
        ${t.status !== "DONE" ? `<button class="btn primary sm" style="margin-top:8px;" onclick="completeTicket('${t.id}')">Mark Ticket Done</button>` : ""}
      </div>
    `).join(""));
  }
  engHtml.push(`
    <div class="card">
      <h3>Flag an Incorrect Response</h3>
      <p class="mono" style="margin-top:-4px;margin-bottom:8px;">Help the assistant learn from mistakes so it doesn't repeat them.</p>
      <div style="display:flex;flex-direction:column;gap:8px;">
        <input id="fbAction" placeholder="What went wrong?" />
        <input id="fbCorrection" placeholder="What should have happened instead?" />
        <input id="fbReason" placeholder="Why / rule reference (optional)" />
        <div><button class="btn secondary" onclick="submitFeedback()">Save Correction</button></div>
      </div>
      ${b.feedback.map(f => `<p class="mono" style="margin-top:8px;">Saved ${f.id}: ${escapeHtml(f.human_correction)}</p>`).join("")}
    </div>
  `);
  document.getElementById("tab-eng").innerHTML = engHtml.join("");

  // Admin-only Trace Tab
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
    `<div class="card"><h3>Audit Timeline (${b.audit_events.length} events)</h3>
      <div style="overflow-x:auto;">
        <table class="audit-table">
          <thead><tr><th>Time</th><th>Event</th><th>Tool</th><th>Tier</th><th>Latency</th><th>Details</th></tr></thead>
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

function changeGroup(changeType) {
  if (["code_patched", "code_rolled_back", "pr_created", "pr_reviewed"].includes(changeType)) return "code";
  if (["prd_saved", "decision_locked", "conflict_recorded", "conflict_resolved"].includes(changeType)) return "plan";
  if (["approval_requested", "approval_decided", "ticket_created", "ticket_updated", "delivery_validated"].includes(changeType)) return "tickets";
  return "status";
}

function renderChangeHistoryTab(b) {
  const all = (b.changes || []).slice().reverse();
  const filtered = selectedChangeFilter === "all"
    ? all
    : all.filter(ch => changeGroup(ch.change_type) === selectedChangeFilter);

  const filters = [
    ["all", `All Changes (${all.length})`],
    ["status", "Status & Context"],
    ["code", "Code & PRs"],
    ["plan", "Plans & Conflicts"],
    ["tickets", "Approvals & Validation"]
  ];

  const itemsHtml = filtered.map(ch => {
    const grp = changeGroup(ch.change_type);
    const tone = ch.change_type === "conflict_recorded" || ch.change_type === "code_rolled_back"
      ? "type-warn"
      : grp === "code" ? "type-code" : grp === "plan" ? "type-plan" : "type-status";
    const isDiff = ch.change_type === "code_patched" && (ch.after_value || "").includes("@@");
    const beforeAfter = isDiff
      ? `<details style="margin-top:6px;"><summary class="mono" style="cursor:pointer;">View Patch Diff on ${escapeHtml(ch.target)}</summary><div style="margin-top:8px;">${renderDiff(ch.after_value)}</div></details>`
      : (ch.before_value || ch.after_value)
        ? `<div class="diff-values">
             ${ch.before_value ? `<span class="val-before">Before: ${escapeHtml(ch.before_value)}</span><span>→</span>` : ""}
             ${ch.after_value ? `<span class="val-after">After: ${escapeHtml(ch.after_value)}</span>` : ""}
           </div>`
        : "";

    return `
      <div class="change-item ${tone}">
        <div class="change-head">
          <div>
            <span class="badge">${escapeHtml(ch.change_type.replace(/_/g, " "))}</span>
            <span class="mono" style="margin-left:6px;">target: ${escapeHtml(ch.target)}</span>
          </div>
          <span class="mono">${escapeHtml(ch.actor_id)} (${escapeHtml(ch.actor_role)}) · ${ch.created_at.slice(0, 19).replace("T", " ")} UTC</span>
        </div>
        <div class="change-summary">${escapeHtml(ch.summary)}</div>
        ${beforeAfter}
      </div>
    `;
  }).join("") || "<p class='mono'>No matching changes recorded yet.</p>";

  document.getElementById("tab-changes").innerHTML = `
    <div class="card">
      <div class="panel-head" style="margin-bottom:10px;">
        <h3>All Changes Performed on This Concern</h3>
        <span class="mono">Newest first · Append-only history</span>
      </div>
      <div class="filter-row">
        ${filters.map(([key, label]) => `
          <button class="filter-pill ${selectedChangeFilter === key ? "active" : ""}" onclick="selectedChangeFilter='${key}';renderChangeHistoryTab(currentBundle)">${escapeHtml(label)}</button>
        `).join("")}
      </div>
      <div class="change-timeline">${itemsHtml}</div>
    </div>
  `;
}

async function loadKbAndWorkflow() {
  const [kbRes, wfRes] = await Promise.all([api("/api/knowledge?include_deprecated=true"), api("/api/config/workflows")]);
  document.getElementById("tab-kb").innerHTML = `
    <div class="card">
      <div class="panel-head" style="margin-bottom:8px;">
        <h3>Knowledge Base (${kbRes.results.length} items)</h3>
        <input id="kbSearchInput" placeholder="Search knowledge..." style="width:240px;" oninput="filterKbItems(this.value)" />
      </div>
      <div id="kbItemsContainer">${renderKbCards(kbRes.results)}</div>
    </div>
    <div class="card">
      <h3>Live Workflow Rules (workflows.yaml)</h3>
      <p class="mono">Editable by <code>compliance_admin</code>.</p>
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
  showToast(approved ? "Plan approved & ticket created" : "Changes requested", "ok");
}

async function reviewPR(prId, merge) {
  const bundle = await api(`/api/cases/${currentCaseId}/prs/${prId}/review`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), merge })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
  showToast(merge ? "Fix merged — awaiting confirmation" : "Fix rejected & reopened", "info");
}

async function completeTicket(ticketId) {
  const bundle = await api(`/api/cases/${currentCaseId}/tickets/${ticketId}/complete`, {
    method: "POST",
    body: JSON.stringify(actorPayload())
  });
  renderBundle(bundle);
  await loadHealthAndCases();
  showToast("Ticket done — ready to verify", "ok");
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
  showToast("Correction saved to knowledge base", "ok");
}

function escapeHtml(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

// Event bindings
document.getElementById("goHomeBtn").onclick = showHome;
document.getElementById("newConcernNavBtn").onclick = showHome;
document.getElementById("backHomeBtn").onclick = showHome;
document.getElementById("modeToggleBtn").onclick = () => setAdminMode(!adminMode);
document.getElementById("retryConnBtn").onclick = loadHealthAndCases;

document.querySelectorAll(".type-btn[data-prefix]").forEach(btn => {
  btn.onclick = () => {
    const desc = document.getElementById("newDesc");
    const prefix = btn.dataset.prefix || "";
    if (!desc.value.startsWith(prefix)) {
      desc.value = prefix + desc.value;
    }
    desc.focus();
  };
});

document.getElementById("newDesc").onkeydown = (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
    e.preventDefault();
    document.getElementById("createCaseBtn").click();
  }
};

document.getElementById("actorRole").onchange = (e) => {
  const info = ROLE_INFO[e.target.value];
  if (info) document.getElementById("actorId").value = info.defaultId;
  updateRoleHint();
};

document.getElementById("caseSearchInput").oninput = renderCaseList;

document.getElementById("createCaseBtn").onclick = async () => {
  const btn = document.getElementById("createCaseBtn");
  const title = document.getElementById("newTitle").value.trim();
  const description = document.getElementById("newDesc").value.trim();
  if (!description) return showToast("Please describe your concern or request first.", "warn");
  setBusy(btn, true, "Analyzing Concern...");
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
    switchTab("chat");
    showToast("Concern submitted", "ok");
  } finally {
    setBusy(btn, false);
  }
};

document.querySelectorAll(".example-pill[data-scenario]").forEach(btn => {
  btn.onclick = () => {
    const s = EXAMPLES[btn.dataset.scenario];
    if (!s) return;
    document.getElementById("newTitle").value = s.title;
    document.getElementById("newDesc").value = s.description;
    document.getElementById("newDesc").focus();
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
  thinking.textContent = "Checking systems and preparing next update...";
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
    body: JSON.stringify({ ...actorPayload(), resolved: true, notes: "Confirmed fixed by requester" })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
  showToast("Marked resolved & closed", "ok");
};

document.getElementById("reopenFixBtn").onclick = async () => {
  const bundle = await api(`/api/cases/${currentCaseId}/validate`, {
    method: "POST",
    body: JSON.stringify({ ...actorPayload(), resolved: false, notes: "Issue still reproducing" })
  });
  renderBundle(bundle);
  await loadHealthAndCases();
  showToast("Concern reopened for follow-up", "warn");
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
  box.innerHTML = "<p>Running 12-case evaluation suite...</p>";
  setBusy(btn, true, "Running...");
  try {
    const r = await api("/api/evals/run", { method: "POST", body: "{}" });
    box.innerHTML = `
      <div class="panel-head">
        <h3>Evaluation Results</h3>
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

setAdminMode(localStorage.getItem("opsflow_admin_mode") === "1");
loadHealthAndCases();
