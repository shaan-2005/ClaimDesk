/* ClaimDesk ops app - vanilla JS, talks to the backend on :8000 */
"use strict";

const API = "http://localhost:8000";
const state = { meta: null, claimId: null, current: null };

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
  { day: "2-digit", month: "short", year: "numeric" }) : "—";
const fmtTs = (ts) => ts ? new Date(ts).toLocaleString("en-IN",
  { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "—";

function fmtWait(seconds, closed) {
  if (closed) return "—";
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))}m`;
  const h = Math.floor(seconds / 3600);
  if (h < 48) return `${h}h`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

function chipClass(status) {
  if (["FAST_TRACK_APPROVED", "APPROVED", "SETTLED"].includes(status)) return "chip-green";
  if (["DOCS_PENDING", "CUSTOMER_CONFIRMATION_PENDING"].includes(status)) return "chip-amber";
  if (["MANUAL_REVIEW", "SENIOR_REVIEW", "SUBMITTED"].includes(status)) return "chip-blue";
  if (status === "REJECT_RECOMMENDED") return "chip-purple";
  if (status === "REJECTED") return "chip-red";
  return "chip-gray";
}

function show(view) {
  for (const v of document.querySelectorAll(".view")) v.hidden = v.id !== "view-" + view;
  window.scrollTo(0, 0);
}

/* ---------- queue ---------- */
async function loadQueue() {
  const status = $("flt-status").value || "ALL";
  const sort = $("flt-sort").value || "waiting";
  const q = $("flt-q").value.trim();
  const params = new URLSearchParams({ status, sort });
  if (q) params.set("q", q);
  const { claims, status_counts } = await api(`/api/claims?${params}`);

  const sel = $("flt-status");
  const keep = sel.value;
  sel.innerHTML = `<option value="ALL">All statuses (${Object.values(status_counts).reduce((a, b) => a + b, 0)})</option>` +
    Object.entries(status_counts).sort().map(([s, n]) =>
      `<option value="${esc(s)}">${esc(labelFor(s))} (${n})</option>`).join("");
  sel.value = keep && sel.querySelector(`option[value="${keep}"]`) ? keep : "ALL";

  $("queue-count").textContent =
    `${claims.length} claim${claims.length === 1 ? "" : "s"} shown · ` +
    `${claims.filter((c) => !c.closed).length} open`;

  const body = $("queue-body");
  if (!claims.length) {
    body.innerHTML = `<tr><td colspan="8"><div class="empty">No claims match this filter.
      Try “All statuses”, or clear the search.</div></td></tr>`;
    return;
  }
  body.innerHTML = claims.map((c) => `
    <tr class="${c.closed ? "closed" : ""}" onclick="openClaim('${esc(c.claim_id)}')">
      <td><span class="cid">${esc(c.claim_id)}</span>
        ${c.missing_documents.length ? `<div class="muted" style="font-size:12px">${c.missing_documents.length} doc${c.missing_documents.length > 1 ? "s" : ""} missing</div>` : ""}
      </td>
      <td>${esc(c.policy_no)}<div class="muted">${esc(c.holder_first_name)}</div></td>
      <td>${esc(c.make_model)}<div class="muted">${esc(c.reg_no)}</div></td>
      <td>${esc(c.type_label)}</td>
      <td><span class="chip ${chipClass(c.status)}">${esc(c.status_label)}</span></td>
      <td class="${!c.closed && c.waiting_seconds > 172800 ? "wait-strong" : ""}">${fmtWait(c.waiting_seconds, c.closed)}</td>
      <td>${fmtTs(c.created_at)}</td>
      <td class="num">${inr(c.estimate_total_inr)}</td>
    </tr>`).join("");
}

function labelFor(value) {
  return state.meta?.statuses?.find((s) => s.value === value)?.label
      || state.meta?.claim_types?.find((s) => s.value === value)?.label || value;
}

/* ---------- claim detail ---------- */
async function openClaim(claimId) {
  state.claimId = claimId;
  const data = await api(`/api/claims/${encodeURIComponent(claimId)}`);
  state.current = data;
  renderDetail(data);
  show("detail");
}

function renderDetail({ claim, policy, garage, engine, events, outbox, can_confirm_rejection, now }) {
  const closed = claim.status in { SETTLED: 1, REJECTED: 1, AUTO_CLOSED: 1, WITHDRAWN: 1 };
  const wait = waitText(claim.status_updated_at, now, closed);
  $("d-header").innerHTML = `
    <div class="d-header">
      <div>
        <h1>${esc(claim.claim_id)} <span class="muted" style="font-weight:400">·
          ${esc(labelFor(claim.claim_type) || claim.claim_type)}</span></h1>
        <div class="muted">${esc(policy.make_model)} · ${esc(policy.reg_no)} ·
          incident ${fmtDate(claim.incident_date)} · in this status ${wait}</div>
      </div>
      <div style="text-align:right">
        <span class="chip ${chipClass(claim.status)}" style="font-size:14px">${esc(labelFor(claim.status))}</span>
        <div class="customer-words" style="margin-top:8px">Customer sees:
          <strong>${esc(customerWord(claim.status))}</strong></div>
      </div>
    </div>`;

  $("d-status").innerHTML = state.meta.statuses.map((s) =>
    `<option value="${s.value}" ${s.value === claim.status ? "selected" : ""}>${esc(s.label)}</option>`).join("");
  $("d-amount").value = claim.approved_amount_inr ?? "";
  $("d-note").value = "";
  $("d-action-msg").hidden = true;
  $("d-confirm-reject").hidden = !can_confirm_rejection;

  const p = policy;
  $("d-policy").innerHTML = kv([
    ["Policy", p.policy_no], ["Holder", p.holder_first_name], ["City", p.city],
    ["Car", p.make_model], ["Registration", p.reg_no],
    ["First registered", fmtDate(p.first_registration_date)],
    ["Policy period", `${fmtDate(p.start_date)} → ${fmtDate(p.end_date)}`],
    ["IDV", inr(p.idv_inr)], ["Zero-dep", p.zero_dep_addon ? "Yes" : "No"],
    ["NCB", p.ncb_percent + "%"], ["Base OD premium", inr(p.base_od_premium_inr)],
  ]) + (garage ? `<div class="explain" style="margin-top:12px">Garage: <strong>${esc(garage.name)}</strong>,
    ${esc(garage.city)} — ${garage.network ? "in network (cashless possible)" : "out of network (reimbursement)"}</div>` : "");

  const d = claim.declarations || {};
  const yesno = (v) => v === true ? "Yes" : v === false ? "No" : "—";
  $("d-incident").innerHTML = kv([
    ["Incident date", fmtDate(claim.incident_date)],
    ["Reported", fmtTs(claim.reported_at)],
    ["Cause", esc(d.cause || "—")],
    ["Valid licence", yesno(d.driver_had_valid_licence)],
    ["Alcohol involved", yesno(d.alcohol_involved)],
    ["Commercial use", yesno(d.commercial_use)],
  ]) + (claim.description ? `<div class="explain" style="margin-top:12px">${esc(claim.description)}</div>` : "");

  const required = state.meta.doc_requirements[claim.claim_type] || [];
  const have = new Set(claim.documents_submitted || []);
  const docRows = [...new Set([...required, ...(claim.documents_submitted || [])])].map((code) => {
    const missing = (claim.missing_documents || []).includes(code);
    const cls = missing ? "missing" : have.has(code) ? "have" : "";
    return `<li class="${cls}">${esc(state.meta.doc_labels[code] || code)}${required.includes(code) ? "" : " <span class='muted'>(optional)</span>"}</li>`;
  }).join("");
  $("d-docs").innerHTML = `<ul class="doclist">${docRows}</ul>` +
    ((claim.missing_documents || []).length
      ? `<div class="explain warn" style="margin-top:10px">Waiting for:
         <strong>${esc((claim.missing_documents || []).map((m) => state.meta.doc_labels[m] || m).join(", "))}</strong>.
         The customer can send these from their tracking page.</div>` : "");

  const lines = (claim.estimate || []).map((l) =>
    `<tr><td>${esc(l.item)}</td><td>${esc(l.part_type)}</td><td class="num">${inr(l.amount_inr)}</td></tr>`).join("");
  $("d-lines").innerHTML = `
    <thead><tr><th>Item</th><th>Part type</th><th class="num">Amount</th></tr></thead>
    <tbody>${lines || `<tr><td colspan="3" class="muted">No estimate lines yet.</td></tr>`}
      <tr class="total"><td colspan="2">Gross estimate</td><td class="num">${inr(claim.estimate_total_inr)}</td></tr>
      <tr class="total"><td colspan="2">Engine payout estimate (after dep. + ₹1,000 deductible)</td>
        <td class="num">${inr(engine.estimated_payable_inr)}</td></tr>
      ${claim.approved_amount_inr != null ? `<tr class="total"><td colspan="2">Approved amount</td>
        <td class="num">${inr(claim.approved_amount_inr)}</td></tr>` : ""}
    </tbody>`;

  const flags = (engine.flags || []).map((f) =>
    `<div class="flag"><code>${esc(f.code)}</code><span>${esc(f.reason)}</span></div>`).join("");
  const b = engine.breakdown || {};
  const bLines = (b.lines || []).map((l) => `
    <tr><td>${esc(l.item || "—")}</td><td>${esc(l.part_type)}</td>
      <td class="num">${inr(l.amount_inr)}</td>
      <td class="num">${l.depreciation_percent}%</td>
      <td class="num">${inr(l.depreciated_inr)}</td></tr>`).join("");
  $("d-engine").innerHTML = `
    <div class="flag rule"><code>${esc(engine.rule)}</code>
      <span>${esc(engine.reason)}</span></div>
    <div class="explain" style="margin-top:8px">Predicted status from this rule:
      <strong>${esc(labelFor(engine.predicted_status))}</strong>
      ${engine.predicted_status === claim.status ? "(matches the current status)" : "(ops has overridden the engine)"}</div>
    ${flags ? `<div style="margin-top:10px">${flags}</div>` : '<div class="muted" style="margin-top:8px">No flags on this claim.</div>'}
    <table class="lines-table" style="margin-top:12px">
      <thead><tr><th>Payout breakdown</th><th>Part</th><th class="num">Estimate</th>
        <th class="num">Dep.</th><th class="num">After dep.</th></tr></thead>
      <tbody>${bLines || '<tr><td colspan="5" class="muted">No estimate lines.</td></tr>'}
        <tr class="total"><td colspan="4">Gross estimate</td><td class="num">${inr(b.gross_inr)}</td></tr>
        <tr><td colspan="4">Less depreciation ${b.zero_dep_applied ? "(zero-dep applied)" : ""}</td>
          <td class="num">− ${inr(b.depreciation_inr)}</td></tr>
        <tr><td colspan="4">Less compulsory deductible</td>
          <td class="num">− ${inr(b.deductible_inr)}</td></tr>
        <tr><td colspan="4">Capped to IDV (${inr(b.idv_inr)})</td>
          <td class="num">${inr(b.estimated_payable_inr)}</td></tr>
      </tbody>
    </table>
    <div class="kv" style="margin-top:10px">
      <div class="row"><span>Car age at incident</span><span>${engine.car_age_months ?? "—"} months</span></div>
      <div class="row"><span>Zero-dep claims used this year</span><span>${engine.approved_claims_this_year} of 2</span></div>
      <div class="row"><span>NCB at stake</span><span>${inr(engine.ncb_stake_inr)}</span></div>
    </div>`;

  const box = (outbox || []).map((o) => `
    <div class="outbox-row">
      <div><code>${esc(o.template)}</code>
        <span class="muted">→ ${esc(o.recipient)}</span>
        <span class="tag-${o.recipient === "ops_lead" ? "internal" : "customer"}">${esc(o.status)}</span>
      </div>
      <div class="t-title">${esc(o.subject)}</div>
      <div class="t-detail">${esc(o.body)}</div>
      <div class="t-time">${fmtTs(o.ts)}</div>
    </div>`).join("");
  $("d-outbox").innerHTML = box || '<div class="muted">No notifications for this claim yet.</div>';

  $("d-history").innerHTML = events.map((e) => `
    <li class="${e.visibility === "internal" ? "internal" : ""}">
      <div class="t-title">${esc(e.title)}</div>
      ${e.detail ? `<div class="t-detail">${esc(e.detail)}</div>` : ""}
      <div class="t-meta">
        <span class="actor actor-${esc(e.actor)}">${esc(e.actor)}</span>
        ${e.visibility === "internal" ? '<span class="tag-internal">internal</span>' : ""}
        ${e.old_status ? `<span>${esc(short(e.old_status))} → ${esc(short(e.new_status))}</span>` : ""}
        <span>${fmtTs(e.ts)}</span>
      </div>
    </li>`).join("");
}

const short = (s) => (state.meta?.statuses?.find((x) => x.value === s)?.label) || s;
const customerWord = (s) => ({
  SUBMITTED: "Submitted", DOCS_PENDING: "Waiting for documents",
  MANUAL_REVIEW: "Under review", SENIOR_REVIEW: "With our senior team",
  CUSTOMER_CONFIRMATION_PENDING: "Your confirmation needed",
  FAST_TRACK_APPROVED: "Approved", APPROVED: "Approved", SETTLED: "Settled",
  REJECT_RECOMMENDED: "Under review", REJECTED: "Rejected", AUTO_CLOSED: "Closed automatically",
  WITHDRAWN: "Withdrawn",
}[s] || s);

function kv(pairs) {
  return `<div class="kv">${pairs.map(([k, v]) =>
    `<div class="row"><span>${esc(k)}</span><span>${v}</span></div>`).join("")}</div>`;
}

function waitText(updated, now, closed) {
  if (!updated || closed) return "—";
  const secs = Math.max(0, (new Date(now) - new Date(updated)) / 1000);
  return fmtWait(secs, false);
}

/* ---------- ops actions ---------- */
async function saveStatus(withNote) {
  const body = { status: $("d-status").value };
  const amount = $("d-amount").value.trim();
  if (amount !== "") {
    const n = Number(amount);
    if (!Number.isFinite(n)) { flash("The approved amount must be a number."); return; }
    if (n < 0) { flash("The approved amount can't be negative."); return; }
    body.approved_amount_inr = n;      // 0 is a valid amount and is stored as-is
  }
  const note = $("d-note").value.trim();
  if (withNote && note) body.note = note;
  try {
    await api(`/api/claims/${encodeURIComponent(state.claimId)}/status`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    await openClaim(state.claimId);   // re-render with the new event in the audit trail
    flash(`Saved — status is now ${short(body.status)}. Audited.`);
  } catch (e) { alert(e.message); }
}

async function saveNote() {
  const note = $("d-note").value.trim();
  if (!note) { alert("Type a note first."); return; }
  try {
    await api(`/api/claims/${encodeURIComponent(state.claimId)}/notes`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ note }),
    });
    await openClaim(state.claimId);
    flash("Internal note added. It is ops-only; the customer never sees it.");
  } catch (e) { alert(e.message); }
}

function flash(msg) {
  const el = $("d-action-msg");
  el.textContent = msg;
  el.hidden = false;
}

async function confirmRejection() {
  if (!confirm("Confirm this rejection?\nThe customer will be told and the decision is audited.")) return;
  const note = $("d-note").value.trim() || "Rejection confirmed by ops after manual review.";
  try {
    await api(`/api/claims/${encodeURIComponent(state.claimId)}/status`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: "REJECTED", note }),
    });
    await openClaim(state.claimId);
    flash("Rejection confirmed — the customer is now told. Audited.");
  } catch (e) { alert(e.message); }
}

async function resetSeed() {
  if (!confirm("Reset the database to the original seed data?\nEvery claim filed since the last reset will be deleted.")) return;
  await api("/api/admin/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  show("queue");
  await loadQueue();
  alert("Database reset to seed data.");
}

/* ---------- boot ---------- */
async function boot() {
  state.meta = await api("/api/meta");
  setInterval(() => {
    $("clock").textContent = new Date().toLocaleTimeString("en-IN",
      { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }, 1000);
  await loadQueue();
  setInterval(() => { if (!$("view-queue").hidden) loadQueue(); }, 10000);
}
boot().catch((e) => {
  $("queue-count").innerHTML =
    `<span style="color:var(--red)">Backend not reachable on ${API} — start it with <code>python start.py</code>.</span>`;
  console.error(e);
});
