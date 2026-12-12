/* ClaimDesk customer app - vanilla JS, talks to the backend on :8000 */
"use strict";

const API = "http://localhost:8000";
const state = { meta: null, policy: null, reg: "", policyNo: "", claimId: null, poll: null,
  draftKey: null };   // draftKey: makes re-submitting a lost confirmation return the same claim

/* ---------- tiny helpers ---------- */
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, options) {
  const res = await fetch(API + path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

const inr = (n) => "₹" + Number(n || 0).toLocaleString("en-IN");
const fmtDate = (d) => d ? new Date(d + (d.length === 10 ? "T00:00:00" : "")).toLocaleDateString("en-IN",
  { day: "numeric", month: "short", year: "numeric" }) : "—";
const fmtTs = (ts) => ts ? new Date(ts).toLocaleString("en-IN",
  { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }) : "—";

/* registration comparison the way the backend does it: letters+digits only */
const normReg = (s) => String(s || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
/* today's date as YYYY-MM-DD in the user's local timezone */
const todayStr = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
const newDraftKey = () =>
  "file-" + (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`);

function chipClass(status) {
  if (["FAST_TRACK_APPROVED", "APPROVED", "SETTLED"].includes(status)) return "chip-green";
  if (status === "DOCS_PENDING" || status === "CUSTOMER_CONFIRMATION_PENDING") return "chip-amber";
  if (["MANUAL_REVIEW", "SENIOR_REVIEW", "SUBMITTED", "REJECT_RECOMMENDED"].includes(status)) return "chip-blue";
  if (status === "REJECTED") return "chip-red";
  return "chip-gray";
}

function show(view) {
  for (const v of document.querySelectorAll(".view")) v.hidden = v.id !== "view-" + view;
  window.scrollTo(0, 0);
}

function go(view) {
  if (state.poll) { clearInterval(state.poll); state.poll = null; }
  if (view === "track") $("track-results").innerHTML = "";
  if (view === "file" && $("file-success").innerHTML) {
    $("file-success").innerHTML = "";   // previous filing's banner: coming back here means a new claim
    $("file-success").hidden = true;
    $("file-rest").hidden = false;
  }
  show(view);
}

/* ---------- track ---------- */
async function findClaims() {
  const err = $("track-error");
  err.hidden = true;
  const policyNo = $("track-policy").value.trim();
  const reg = $("track-reg").value.trim();
  if (!policyNo || !reg) {
    err.textContent = "Please enter both your policy number and your vehicle registration.";
    err.hidden = false;
    return;
  }
  try {
    const data = await api(`/api/my/claims?policy_no=${encodeURIComponent(policyNo)}&reg_no=${encodeURIComponent(reg)}`);
    state.policyNo = policyNo.toUpperCase();
    state.reg = reg;
    renderTrackResults(data);
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false;
  }
}

function renderTrackResults({ policy, claims }) {
  const box = $("track-results");
  if (!claims.length) {
    box.innerHTML = `
      <div class="card" style="text-align:center">
        <h2>No claims yet</h2>
        <p class="muted">Hello ${esc(policy.holder_first_name)} — your ${esc(policy.make_model)}
        (${esc(policy.reg_no)}) has no claims on file.</p>
        <button class="btn btn-primary" onclick="prefillAndGoFile()">File a claim</button>
      </div>`;
    return;
  }
  box.innerHTML = `
    <p class="muted" style="margin:18px 2px 2px">Hello ${esc(policy.holder_first_name)} —
      ${esc(policy.make_model)}, ${esc(policy.reg_no)}. Tap a claim to see where it stands.</p>
    ${claims.map((c) => `
      <div class="card claim-row" onclick="openClaim('${esc(c.claim_id)}')">
        <div>
          <span class="id">${esc(c.claim_id)}</span> · ${esc(c.type_label)}
          <div class="meta">Incident ${fmtDate(c.incident_date)} · updated ${fmtTs(c.status_updated_at)}</div>
        </div>
        <span class="chip ${chipClass(c.status)}">${esc(c.status_plain)}</span>
      </div>`).join("")}`;
}

function prefillAndGoFile() {
  $("file-policy").value = state.policyNo || "";
  $("file-reg").value = state.reg || "";
  go("file");
}

/* ---------- claim detail ---------- */
async function openClaim(claimId) {
  state.claimId = claimId;
  await refreshClaim();
  show("claim");
  if (state.poll) clearInterval(state.poll);
  state.poll = setInterval(refreshClaim, 8000);   // live updates while the page is open
}

async function refreshClaim() {
  try {
    const data = await api(`/api/my/claims/${encodeURIComponent(state.claimId)}` +
      `?policy_no=${encodeURIComponent(state.policyNo)}&reg_no=${encodeURIComponent(state.reg)}`);
    renderClaim(data);
  } catch (e) { /* transient network hiccup - keep showing the last render */ }
}

function renderClaim({ claim, policy, garage, status_plain, next_step, payout_estimate_inr,
                       missing_document_labels, events }) {
  $("claim-header").innerHTML = `
    <div class="claim-head">
      <div>
        <h1 style="margin:0">${esc(claim.claim_id)}</h1>
        <div class="sub">${esc(typeLabel(claim.claim_type))} · incident ${fmtDate(claim.incident_date)}
          ${garage ? "· " + esc(garage.name) : ""}</div>
      </div>
      <span class="chip ${chipClass(claim.status)}" style="font-size:14px">${esc(status_plain)}</span>
    </div>`;

  // The FIRST thing on the page: does the customer need to do anything?
  const icon = next_step.level === "action" ? "!" : next_step.level === "done" ? "✓" : "i";
  // Remember which boxes the customer had ticked, so the 8-second refresh
  // re-rendering this panel doesn't wipe their selection mid-way.
  const prevTicks = {};
  for (const el of document.querySelectorAll("#next-step input[data-send]")) {
    prevTicks[el.dataset.send] = el.checked;
  }
  let docPanel = "";
  if (claim.status === "DOCS_PENDING" && (claim.missing_documents || []).length) {
    docPanel = `
      <div class="send-docs">
        <p class="hint">Tick what you can send us now — the claim moves forward the moment we have it.</p>
        ${(claim.missing_documents || []).map((code) => `
          <label class="doc-tick">
            <input type="checkbox" data-send="${esc(code)}">
            ${esc(docLabel(code))}
          </label>`).join("")}
        <button class="btn btn-primary" onclick="sendDocuments()">Send documents</button>
        <div id="send-error" class="error" hidden></div>
      </div>`;
  }
  let decisionPanel = "";
  if (claim.status === "CUSTOMER_CONFIRMATION_PENDING") {
    decisionPanel = `
      <div class="decision">
        <p class="hint">This is your call. If you go ahead we process the claim normally;
          if you withdraw, nothing is paid and your no-claim bonus is protected.</p>
        <div class="action-btns">
          <button class="btn btn-primary" onclick="decideClaim('continue')">Go ahead with the claim</button>
          <button class="btn btn-ghost" onclick="decideClaim('withdraw')">Don't file it — withdraw</button>
        </div>
        <div id="decision-error" class="error" hidden></div>
      </div>`;
  }
  $("next-step").innerHTML = `
    <div class="next-step ${next_step.level}">
      <h2><span class="icon">${icon}</span>${esc(next_step.title)}</h2>
      <p>${esc(next_step.body)}</p>
      ${next_step.items?.length ? `<ul>${next_step.items.map((i) => `<li>${esc(i)}</li>`).join("")}</ul>` : ""}
      ${docPanel}
      ${decisionPanel}
    </div>`;
  // Put the customer's ticks back exactly as they were.
  for (const el of document.querySelectorAll("#next-step input[data-send]")) {
    if (el.dataset.send in prevTicks) el.checked = prevTicks[el.dataset.send];
  }

  const evItems = events.map((e) => `
    <li>
      <div class="t-title">${esc(e.title)}</div>
      ${e.detail ? `<div class="t-detail">${esc(e.detail)}</div>` : ""}
      <div class="t-time">${fmtTs(e.ts)}</div>
    </li>`).join("");
  $("timeline").innerHTML = `<ul class="timeline">${evItems}</ul>`;

  const required = requiredDocsFor(claim.claim_type);
  const have = new Set(claim.documents_submitted || []);
  const docRows = required.map((d) => {
    const isMissing = (claim.missing_documents || []).includes(d);
    return `<li class="${have.has(d) ? "have" : (isMissing ? "missing" : "")}">
              ${esc(docLabel(d))}${isMissing ? " — we're waiting for this" : ""}</li>`;
  }).join("");

  const lines = (claim.estimate || []).map((l) =>
    `<div class="row"><span>${esc(l.item)} <span class="muted">(${esc(l.part_type)})</span></span>
     <span>${inr(l.amount_inr)}</span></div>`).join("");
  const showPayout = payout_estimate_inr !== null && payout_estimate_inr !== undefined;
  const amounts = `
    <div class="amounts">
      <div class="row"><span>Repair estimate total</span><span>${inr(claim.estimate_total_inr)}</span></div>
      ${showPayout ? `<div class="row total"><span>Our current estimate to pay you</span>
        <span>${inr(payout_estimate_inr)}</span></div>
        <div class="note">After depreciation and the ₹1,000 deductible. The final amount is confirmed during review.</div>` : ""}
    </div>`;

  $("claim-details").innerHTML = `
    <div class="card kv">
      <div>
        <h3>Your policy</h3>
        <div class="row"><span>Policy</span><span>${esc(policy.policy_no)}</span></div>
        <div class="row"><span>Insured</span><span>${esc(policy.holder_first_name)}</span></div>
        <div class="row"><span>Valid</span><span>${fmtDate(policy.start_date)} → ${fmtDate(policy.end_date)}</span></div>
        <div class="row"><span>Zero-dep add-on</span><span>${policy.zero_dep_addon ? "Yes" : "No"}</span></div>
      </div>
      <div>
        <h3>Vehicle &amp; incident</h3>
        <div class="row"><span>Car</span><span>${esc(policy.make_model)}</span></div>
        <div class="row"><span>Registration</span><span>${esc(policy.reg_no)}</span></div>
        <div class="row"><span>Incident date</span><span>${fmtDate(claim.incident_date)}</span></div>
        <div class="row"><span>Garage</span><span>${esc(garage ? garage.name + (garage.network ? " (network)" : " (out of network)") : "—")}</span></div>
      </div>
      <div>
        <h3>Documents</h3>
        <ul class="doclist">${docRows}</ul>
      </div>
      <div>
        <h3>Amounts</h3>
        ${lines || '<div class="muted">No repair lines yet — the garage can add them later.</div>'}
        ${amounts}
      </div>
    </div>
    ${claim.description ? `<div class="card"><h3 style="margin:0 0 6px;font-size:11.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)">What you told us</h3>
      ${esc(claim.description)}</div>` : ""}`;
}

/* the customer's way out of DOCS_PENDING: send what's missing */
async function sendDocuments() {
  const err = $("send-error");
  err.hidden = true;
  const codes = [...document.querySelectorAll("#next-step input[data-send]:checked")]
    .map((el) => el.dataset.send);
  if (!codes.length) {
    err.textContent = "Tick at least one document to send.";
    err.hidden = false;
    return;
  }
  try {
    const data = await api(`/api/my/claims/${encodeURIComponent(state.claimId)}/documents`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ policy_no: state.policyNo, reg_no: state.reg, documents: codes }),
    });
    renderClaim(data);          // server returns the fresh claim, banner and timeline update
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false;
  }
}

/* PC7: the customer's choice on an NCB advisory */
async function decideClaim(decision) {
  if (decision === "withdraw"
      && !confirm("Withdraw this claim?\nNothing will be paid, and your no-claim bonus stays protected.")) {
    return;
  }
  const err = $("decision-error");
  if (err) err.hidden = true;
  try {
    const data = await api(`/api/my/claims/${encodeURIComponent(state.claimId)}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ policy_no: state.policyNo, reg_no: state.reg, decision }),
    });
    renderClaim(data);          // server returns the fresh claim, banner and timeline
  } catch (e) {
    if (err) { err.textContent = e.message; err.hidden = false; }
  }
}

function typeLabel(type) {
  const t = state.meta?.claim_types?.find((x) => x.value === type);
  return t ? t.label : type;
}

function docLabel(code) {
  return state.meta?.doc_labels?.[code] || code;
}

function requiredDocsFor(type) {
  return (state.meta?.doc_requirements?.[type]) || [];
}

/* ---------- file a claim ---------- */
async function loadMeta() {
  if (!state.meta) state.meta = await api("/api/meta");
}

async function initFileForm() {
  await loadMeta();
  const m = state.meta;
  $("f-type").innerHTML = m.claim_types.map((t) => `<option value="${t.value}">${esc(t.label)}</option>`).join("");
  $("f-cause").innerHTML = m.causes.map((c) => `<option value="${c.value}">${esc(c.label)}</option>`).join("");
  $("f-garage").innerHTML = '<option value="">Choose a garage…</option>' + m.garages.map((g) =>
    `<option value="${g.garage_id}">${esc(g.name)} — ${esc(g.city)}${g.network ? " (network)" : " (out of network)"}</option>`).join("");
  $("f-incident").value = todayStr();
  $("f-incident").max = todayStr();   // the incident can't be in the future
  $("f-type").onchange = renderDocTicks;
  $("f-garage").onchange = garageNote;
  if (!$("f-lines").rows.length) addLine();
  renderDocTicks();
}

async function lookupPolicy() {
  const err = $("file-policy-error");
  err.hidden = true;
  $("file-policy-card").innerHTML = "";
  const policyNo = $("file-policy").value.trim();
  const reg = $("file-reg").value.trim();
  if (!policyNo || !reg) {
    err.textContent = "Please enter both your policy number and your vehicle registration.";
    err.hidden = false;
    return;
  }
  try {
    const { policy } = await api(`/api/policy-lookup?policy_no=${encodeURIComponent(policyNo)}&reg_no=${encodeURIComponent(reg)}`);
    state.policy = policy;
    state.policyNo = policy.policy_no;
    state.reg = reg;
    $("file-policy-card").innerHTML = `
      <div class="policy-chip">
        <b>✓ ${esc(policy.holder_first_name)}'s ${esc(policy.make_model)}</b>
        <span>${esc(policy.reg_no)}</span>
        <span>Valid ${fmtDate(policy.start_date)} → ${fmtDate(policy.end_date)}</span>
      </div>`;
    $("file-rest").hidden = false;
    await initFileForm();
    $("file-rest").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false;
    $("file-rest").hidden = true;
  }
}

/* Fix: if the policy number or registration is edited after verification,
   the customer must re-verify before filing. Switching to a different policy
   wipes the old claim details and document selections - they belong to
   the previous car. */
function onFileIdentityInput() {
  if (!state.policy) return;                    // nothing verified yet
  const p = $("file-policy").value.trim().toUpperCase();
  const r = normReg($("file-reg").value);
  const vp = state.policy.policy_no.toUpperCase();
  const vr = normReg(state.policy.reg_no);
  if (p === vp && r === vr) return;             // still the verified identity
  const switchedPolicy = p !== vp;
  state.policy = null;                          // verification is void now
  state.draftKey = null;                        // a new identity means a new claim
  $("file-policy-card").innerHTML = "";
  $("file-rest").hidden = true;
  if (switchedPolicy) clearClaimDraft();
  // The verified details below are already cleared and hidden, so no warning text.
  const err = $("file-policy-error");
  err.textContent = "";
  err.hidden = true;
}

function clearClaimDraft() {
  // Blank slate for the next car: claim details + document selections.
  if (!state.meta) return;
  $("f-desc").value = "";
  $("f-incident").value = todayStr();
  $("f-garage").value = "";
  $("f-licence").checked = true;
  $("f-alcohol").checked = false;
  $("f-commercial").checked = false;
  $("f-lines").innerHTML = "";
  addLine();
  garageNote();
  renderDocTicks(true);        // re-rendered with nothing ticked
}

function garageNote() {
  const g = state.meta.garages.find((x) => x.garage_id === $("f-garage").value);
  $("garage-note").textContent = !g ? "" :
    g.network ? "Network garage — repairs can be cashless for approved claims."
              : "Out-of-network garage — you pay the garage and we reimburse you.";
}

function renderDocTicks(resetChecked = false) {
  const type = $("f-type").value;
  const required = requiredDocsFor(type);
  const checked = resetChecked ? [] : [...document.querySelectorAll("#f-docs input:checked")]
    .map((el) => el.dataset.doc);
  $("f-docs").innerHTML = Object.keys(state.meta.doc_labels).map((code) => `
    <label class="doc-tick">
      <input type="checkbox" data-doc="${code}" ${checked.includes(code) ? "checked" : ""}>
      ${esc(state.meta.doc_labels[code])}
      ${required.includes(code) ? '<span class="req">needed</span>' : ""}
    </label>`).join("");
}

function addLine() {
  const options = (state.meta?.part_types || ["metal"]).map((p) =>
    `<option value="${p}">${p[0].toUpperCase() + p.slice(1)}</option>`).join("");
  const tr = document.createElement("tr");
  tr.innerHTML = `
    <td><input class="line-item" placeholder="e.g. Front bumper"></td>
    <td><select class="line-type">${options}</select></td>
    <td><input class="line-amt" type="number" min="0" step="1" placeholder="0" inputmode="numeric"></td>
    <td><button class="rm" title="Remove line" onclick="this.closest('tr').remove();updateTotal()">✕</button></td>`;
  $("f-lines").appendChild(tr);
  tr.querySelector(".line-amt").addEventListener("input", updateTotal);
  updateTotal();
}

function updateTotal() {
  let total = 0;
  for (const amt of document.querySelectorAll("#f-lines .line-amt")) total += Number(amt.value || 0);
  $("f-total").textContent = inr(total);
}

async function submitClaim() {
  const err = $("file-error");
  err.hidden = true;
  const fail = (msg) => { err.textContent = msg; err.hidden = false; window.scrollTo(0, document.body.scrollHeight); };
  if (!state.policy) return fail("Find your policy first.");
  // The policy/registration inputs must still match what we verified.
  if ($("file-policy").value.trim().toUpperCase() !== state.policy.policy_no.toUpperCase()
    || normReg($("file-reg").value) !== normReg(state.policy.reg_no)) {
    $("file-rest").hidden = true;
    return fail("Your policy or registration changed — click “Find my policy” to verify again before filing.");
  }
  const incident = $("f-incident").value;
  const description = $("f-desc").value.trim();
  const garage = $("f-garage").value;
  if (!incident) return fail("Please add the date of the incident.");
  if (incident > todayStr()) return fail("The incident date can't be in the future — please check it.");
  if (!description) return fail("Please tell us briefly what happened — even a few words help.");
  if (!garage) return fail("Please choose a garage (or the nearest one to you).");

  const documents_submitted = [...document.querySelectorAll("#f-docs input:checked")]
    .map((el) => el.dataset.doc);
  const estimate = [];
  for (const tr of document.querySelectorAll("#f-lines tr")) {
    const item = tr.querySelector(".line-item").value.trim();
    const amount = Number(tr.querySelector(".line-amt").value || 0);
    // A row with neither a name nor an amount is just an empty row: ignore it.
    if (!item && !amount) continue;
    // Never silently drop an amount the customer typed: it must have a name,
    // otherwise the form total and the saved claim disagree (and tracking shows ₹0).
    if (!item) return fail("Please give each repair line a short name (for example “Front bumper”).");
    if (!Number.isFinite(amount)) return fail("Each repair amount must be a number.");
    if (amount < 0) return fail("Repair amounts can't be negative — please check the estimate lines.");
    estimate.push({
      item,
      part_type: tr.querySelector(".line-type").value,
      amount_inr: amount,
    });
  }

  // One draft = one claim. If the save succeeds but this confirmation is lost
  // (network drop, accidental refresh, second click), re-submitting with the
  // same key returns the claim that was already filed - no duplicate.
  if (!state.draftKey) state.draftKey = newDraftKey();

  const btn = document.querySelector("#view-file .btn-lg");
  btn.disabled = true;
  try {
    const out = await api("/api/claims", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        policy_no: state.policyNo,
        reg_no: state.reg,                       // checked at lookup; backend re-verifies if present
        idempotency_key: state.draftKey,         // retry-safety: same draft, same claim
        claim_type: $("f-type").value,
        incident_date: incident,
        description,
        garage_id: garage,
        declarations: {
          driver_had_valid_licence: $("f-licence").checked,
          alcohol_involved: $("f-alcohol").checked,
          commercial_use: $("f-commercial").checked,
          cause: $("f-cause").value,
        },
        documents_submitted,
        estimate,
      }),
    });
    state.claimId = out.claim_id;
    state.draftKey = null;      // filed and confirmed - a new submit starts a new claim
    renderSuccess(out);
  } catch (e) {
    fail(e.message);
  } finally {
    btn.disabled = false;
  }
}

function renderSuccess(out) {
  $("file-rest").hidden = true;
  $("file-success").hidden = false;
  const missing = out.missing_document_labels || [];
  const next = out.next_step;
  const icon = next?.level === "action" ? "!" : next?.level === "done" ? "✓" : "i";
  const missingNote = missing.length
    ? `<div class="next-step action" style="text-align:left;margin-top:18px">
         <h2><span class="icon">!</span>One more thing: documents pending</h2>
         <p style="margin:0">Please send us: <strong>${esc(missing.join(", "))}</strong>.
         Your claim is filed and saved — you can send them right now, or from the tracking page whenever you're ready.</p>
       </div>`
    : "";
  $("file-success").innerHTML = `
    <div class="card success-banner">
      <span class="icon-big">✓</span>
      <h2 style="margin:14px 0 2px">Your claim is filed</h2>
      <div class="claim-ref">${esc(out.claim_id)}</div>
      <p class="muted" style="margin:8px 0 0">Keep this claim ID handy — use it with your policy number
        to track the claim any time.</p>
      <p class="muted" style="margin:8px 0 0">Status right now:
        <span class="chip ${chipClass(out.status)}">${esc(out.status_plain)}</span></p>
      ${next ? `<div class="next-step ${next.level}" style="text-align:left;margin-top:18px">
        <h2><span class="icon">${icon}</span>What happens next</h2>
        <p style="margin:0">${esc(next.title)}. ${esc(next.body)}</p>
        ${next.items?.length ? `<ul>${next.items.map((i) => `<li>${esc(i)}</li>`).join("")}</ul>` : ""}
      </div>` : ""}
      ${missingNote}
      <div class="success-actions">
        ${missing.length
          ? `<button class="btn btn-primary" onclick="trackAfterFile(true)">Send documents now</button>`
          : `<button class="btn btn-primary" onclick="trackAfterFile(true)">Track this claim</button>`}
        <button class="btn btn-ghost" onclick="trackAfterFile(false)">All my claims</button>
        <button class="btn btn-ghost" onclick="fileAnother()">File another claim</button>
      </div>
    </div>`;
  window.scrollTo(0, 0);
}

function trackAfterFile(openClaimDetail) {
  $("track-policy").value = state.policyNo;
  $("track-reg").value = state.reg;
  go("track");
  findClaims().then(() => {
    if (openClaimDetail && state.claimId) openClaim(state.claimId);
  });
}

/* fresh claim on the same (still-verified) policy */
function fileAnother() {
  state.claimId = null;
  state.draftKey = null;
  clearClaimDraft();
  $("file-success").innerHTML = "";
  $("file-success").hidden = true;
  $("file-rest").hidden = false;
  window.scrollTo(0, 0);
}

/* ---------- Level 3: filing assistant ---------- */
const chat = {
  sessionId: null,
  messages: [],        // {role, content} actually sent to the model
  busy: false,
  log: [],             // tool calls for the activity log
  configured: null,
  greeted: false,      // only show the intro bubble once per conversation
};

function chatSessionId() {
  if (!chat.sessionId) {
    chat.sessionId = "cust-" + Date.now().toString(36) + "-" +
      Math.random().toString(36).slice(2, 8);
  }
  return chat.sessionId;
}

function toggleChat() {
  const panel = $("chat-panel");
  panel.hidden = !panel.hidden;
  if (!panel.hidden) {
    $("chat-input").focus();
    if (!chat.greeted) {
      chat.greeted = true;
      addChat("assistant",
        "Hi! I can help you file a car insurance claim. To start, what's your policy number " +
        "and vehicle registration? For example MP-1006 and KA-03-LM-4321.");
    }
  }
}

function toggleToolLog() {
  const list = $("chat-tools");
  list.hidden = !list.hidden;
}

function addChat(role, text) {
  const log = $("chat-log");
  const el = document.createElement("div");
  el.className = "chat-msg " + role;
  el.textContent = text;
  log.appendChild(el);
  log.scrollTop = log.scrollHeight;
  return el;
}

function setChatNote(text) {
  $("chat-note").textContent = text || "";
}

function chatKey(e) {
  // Enter sends; Shift+Enter adds a newline.
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendChat(e);
  }
}

function renderToolLog() {
  $("chat-toolcount").textContent = String(chat.log.length);
  $("chat-toolwrap").hidden = chat.log.length === 0;
  const box = $("chat-tools");
  box.innerHTML = chat.log.map((t) => {
    const okClass = t.ok ? "tool-ok" : "tool-fail";
    const mark = t.ok ? "ok" : "failed";
    return `<div class="chat-tool">
      <span class="tool-name">${esc(t.name)}</span>
      <span class="${okClass}"> · ${mark}</span>
      <pre>in: ${esc(JSON.stringify(t.arguments))}
out: ${esc(t.summary)}</pre>
    </div>`;
  }).join("");
}

function toolSummary(name, result) {
  if (!result || typeof result !== "object") return String(result);
  if (result.ok === false) return result.error || "error";
  if (name === "get_policy" && result.policy) {
    const p = result.policy;
    return `${p.policy_no} · ${p.make_model} · ${p.reg_no}`;
  }
  if (name === "list_garages") return `${(result.garages || []).length} garages`;
  if (name === "get_required_documents") {
    return (result.documents || []).map((d) => d.label).join(", ") || "none";
  }
  if (name === "file_claim") {
    return `filed ${result.claim_id || ""} · ${result.status || ""}`.trim();
  }
  if (name === "get_claim_status") {
    if (result.claims) return `${result.claims.length} claim(s)`;
    return `${result.claim_id || ""} · ${result.status || ""}`.trim();
  }
  return "ok";
}

async function sendChat(event) {
  if (event) event.preventDefault();
  if (chat.busy) return;
  const input = $("chat-input");
  const text = input.value.trim();
  if (!text) return;

  input.value = "";
  setChatNote("");
  addChat("user", text);
  chat.messages.push({ role: "user", content: text });

  chat.busy = true;
  $("chat-send").disabled = true;
  const pending = addChat("pending", "Checking…");

  try {
    const out = await api("/api/assistant/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: chatSessionId(), messages: chat.messages }),
    });
    pending.remove();
    const reply = (out.reply || "").trim() || "Sorry, I couldn't answer that. Please try again.";
    addChat("assistant", reply);
    chat.messages.push({ role: "assistant", content: reply });

    if (Array.isArray(out.tool_log) && out.tool_log.length) {
      for (const t of out.tool_log) {
        chat.log.push({ name: t.name, arguments: t.arguments || {}, ok: !!t.ok,
                        summary: toolSummary(t.name, t.result) });
      }
      renderToolLog();
    }
    if (out.stopped === "tool_limit") {
      setChatNote("This answer needed too many steps. For anything complex, the claims team can help.");
    }
  } catch (err) {
    pending.remove();
    const msg = err.message || "The assistant is unavailable.";
    if (/CLAIMDESK_LLM|API_KEY|restart the app|not set|configured/i.test(msg)) {
      addChat("system", "The assistant isn't set up yet. Use “File a claim” or the tracking page meanwhile.");
    } else {
      addChat("system", "Sorry — I couldn't reach the assistant. Please try again.");
    }
    setChatNote(msg);
    // Drop the un-answered user turn so a retry doesn't duplicate it.
    chat.messages.pop();
  } finally {
    chat.busy = false;
    $("chat-send").disabled = false;
    input.focus();
  }
}

/* ---------- boot ---------- */
document.addEventListener("DOMContentLoaded", () => {
  loadMeta().catch(() => {});
  $("track-reg").addEventListener("keydown", (e) => e.key === "Enter" && findClaims());
  $("track-policy").addEventListener("keydown", (e) => e.key === "Enter" && findClaims());
  // Re-verify whenever the policy/registration identity is edited after lookup.
  $("file-policy").addEventListener("input", onFileIdentityInput);
  $("file-reg").addEventListener("input", onFileIdentityInput);
});
