# ClaimDesk

Car insurance claims for both sides of the counter: a customer app for filing and tracking a claim in plain words, an ops desk for working the queue, and one shared backend with the triage, payout and SLA automation from the ops playbook.

Project docs: [Product note](PRODUCT-NOTE.md) · [Decision log](DECISION-LOG.md).

- **Customer app** → http://localhost:3000
- **Ops app** → http://localhost:3001
- **Backend API** → http://localhost:8000 (also serves the judges' `check_practice.py`)

Python 3.10+ standard library only — nothing to `pip install`.

## Run it (3 commands or fewer)

```
cd app
python start.py
```

`start.py` starts all three services, creates and seeds the SQLite database on first run, and keeps your data across restarts. Then open http://localhost:3000 and http://localhost:3001 (or run each service separately: `python backend/server.py`, `python -m http.server 3000 -d customer`, `python -m http.server 3001 -d ops`).

Optional third command, from the repo root, to score the API against the practice claims:

```
python 2-student-kit/check_practice.py http://localhost:8000
```

**Reset to seed data:** the "Reset seed data" button in the ops app, or `POST /api/admin/reset`. The database file lives at `app/data/claimdesk.db` and is created on first run.

## Architecture diagram

```mermaid
flowchart LR
    subgraph Browser
        C[Customer app\n:3000\nstatic HTML/CSS/JS]
        O[Ops app\n:3001\nstatic HTML/CSS/JS]
    end
    subgraph OnePython["python start.py (one process, three services)"]
        S[Backend API :8000\nstdlib http.server, JSON in/out]
        Q[Static file servers\nfor :3000 and :3001]
    end
    D[(SQLite\napp/data/claimdesk.db)]
    K[2-student-kit/data/*.json\nseed + policy + garage source of truth]

    C -- "fetch /api/my/*, /api/policy-lookup, POST /api/claims" --> S
    O -- "fetch /api/claims*, POST status/notes, reset" --> S
    J[judges' check_practice.py] -- "POST /api/admin/reset, /api/claims, /api/admin/run-sla" --> S
    S --> D
    S -- "seed on first run + reset" --> K
```

| Part | Port | Serves |
|---|---|---|
| Customer app | 3000 | `app/customer/` — file a claim, track with next-step banner, send missing documents |
| Ops app | 3001 | `app/ops/` — queue with status filter + waiting-longest sort, claim detail, status changes, internal notes, audit trail, reset |
| Backend API | 8000 | `app/backend/` — all JSON endpoints below, the triage engine (`rules.py`), SQLite persistence (`db.py`) |

Both apps talk to the same backend and the same database, so a claim filed at :3000 appears at :3001, and an ops update appears on the customer's tracking page (which also polls every 8 s).

## API documentation

Base URL: `http://localhost:8000` — JSON in, JSON out. All timestamps are IST with no timezone suffix.

### Contract endpoints (used by the judges' script)

**POST /api/admin/reset**
- What it does: drops everything and restores exactly the seed data (`2-student-kit/data/seed_claims.json`).
- Request body: `{}` 
- Response: `{"ok": true, "reset_to": "seed_claims.json"}`
- Example: `curl -X POST http://localhost:8000/api/admin/reset -d "{}" -H "Content-Type: application/json"`

**POST /api/claims**
- What it does: files a claim, runs document check, payout estimate, flags and triage rules R1–R8, writes notifications. Registration is *not* required here (the judges' claims carry none); when a `reg_no` is sent it is verified against the policy.
- Request body: one claim object, same shape as `practice_claims.json` — `policy_no`, `claim_type` (accident|theft|flood|glass), `incident_date`, optional `claim_id`, `garage_id`, `description`, `declarations {driver_had_valid_licence, alcohol_involved, commercial_use, cause}`, `documents_submitted []`, `estimate [{item, part_type, amount_inr}]`.
- Response: `{"claim_id", "status", "flags", "estimated_payable_inr", "missing_documents", "notifications"}` (plus `status_plain`, `missing_document_labels`, `explanation` for the UI).
- Example:
```json
// request
{"policy_no":"MP-1006","claim_type":"glass","incident_date":"2026-12-10","garage_id":"G-01",
 "description":"Stone chipped the windshield.","declarations":{"driver_had_valid_licence":true,"alcohol_involved":false,"commercial_use":false,"cause":"glass_damage"},
 "documents_submitted":["RC","REPAIR_ESTIMATE"],"estimate":[{"item":"Windshield","part_type":"glass","amount_inr":11000},{"item":"Labour","part_type":"labour","amount_inr":1500}]}
// response
{"claim_id":"CL-0117","status":"DOCS_PENDING","flags":[],"estimated_payable_inr":11500,
 "missing_documents":["PHOTOS"],"notifications":["ACK","DOCS_MISSING"], ... }
```

**POST /api/admin/run-sla**
- What it does: runs SLA rules S1–S3 as of `now` — sends reminders, auto-closes stale DOCS_PENDING claims, alerts the ops lead on review breaches. Side effects are persisted and audited.
- Request body: `{"now": "2026-12-12T18:00:00"}`
- Response: `{"actions": [{"claim_id", "action": "REMINDER_SENT" | "AUTO_CLOSED" | "SLA_BREACH"}]}`
- Example on seed data with `now=2026-12-12T18:00:00`: `{"actions":[{"claim_id":"CL-0111","action":"REMINDER_SENT"},{"claim_id":"CL-0113","action":"AUTO_CLOSED"},{"claim_id":"CL-0115","action":"SLA_BREACH"}]}`

### Customer app endpoints

**GET /api/policy-lookup?policy_no=MP-1001&reg_no=KA-01-AB-1234**
- What it does: identifies the policy by number **and** verifies the vehicle registration matches it (the registration check lives here, not in the filing endpoint).
- Response: `{"policy": {policy_no, holder_first_name, make_model, reg_no, idv_inr, start_date, end_date, zero_dep_addon, ...}}`; 404 with a friendly message if either doesn't match.

**GET /api/my/claims?policy_no=&reg_no=** — the customer's claims, newest first, with plain-word statuses.

**GET /api/my/claims/{claim_id}?policy_no=&reg_no=**
- What it does: the tracking page's data — status in plain words, a `next_step` banner (action needed / nothing to do / done), the customer-visible timeline (internal notes never appear), documents with what's missing, and the payout estimate.
- Response: `{"claim", "policy", "garage", "status_plain", "next_step", "payout_estimate_inr", "missing_document_labels", "events"}`

**POST /api/my/claims/{claim_id}/documents**
- What it does: the customer sends documents that were missing. Only the actually-missing ones are accepted, only while the claim is DOCS_PENDING, and only with matching policy + registration. The engine then re-runs triage — once nothing is missing the claim leaves DOCS_PENDING (e.g. straight to FAST_TRACK_APPROVED).
- Request body: `{"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "documents": ["PHOTOS"]}`
- Response: the same shape as the tracking endpoint, refreshed.

**GET /api/meta** — form metadata: claim types, causes, part types, document requirements per claim type with friendly labels, statuses, garages.

### Ops app endpoints

**GET /api/claims?status=DOCS_PENDING&sort=waiting&q=CL-01** — the queue. `status=ALL` default, `sort=waiting` (longest first, closed claims sink) or `newest`; `q` searches claim id, policy, holder, registration. Response: `{"claims": [...with waiting_seconds, status_counts...]}`.

**GET /api/claims/{claim_id}** — everything ops needs: claim, policy, vehicle, garage, documents with missing ones flagged, estimate lines, engine decision (`flags` with reasons, payout, explanation, car age, zero-dep usage, NCB at stake) and the full audit trail (internal events included).

**POST /api/claims/{claim_id}/status**
- What it does: ops changes the status. Records a customer-visible "Update: …" timeline event (plain words) and, if a note is supplied, a separate internal note event. No-op changes are rejected.
- Request body: `{"status": "APPROVED", "approved_amount_inr": 11500, "note": "Verified with garage."}`
- Response: `{"ok": true, "claim_id", "status"}`

**POST /api/claims/{claim_id}/notes**
- What it does: adds an internal note to the audit trail. Never shown to the customer.
- Request body: `{"note": "Customer prefers cashless."}`

## Demo credentials (from the seed data)

| Policy | Registration | Holder / car |
|---|---|---|
| MP-1001 | KA-01-AB-1234 | Arjun — Hyundai i20 (zero-dep) |
| MP-1006 | KA-03-LM-4321 | Neha — Maruti Baleno |
| MP-1011 | GJ-01-WX-7788 | Manoj — Maruti Dzire |
| MP-1012 | KL-07-YZ-9900 | Divya — Honda Amaze |

Use any policy + registration pair from `2-student-kit/data/policies.json` in the customer app at :3000.

## Level 3 option chosen

**3A — a chat assistant in the customer app that helps file a claim.**

A floating **“Ask ClaimDesk”** panel in the customer app runs a tool-calling agent
(OpenAI-compatible API, model `vultr/glm-5.3`). The agent can only act through five
tools, each of which calls the existing public API — it never touches SQLite:

| Tool | What it does |
|---|---|
| `get_policy` | Verify policy number + registration; returns policy and car details |
| `list_garages` | Garages with the network / cashless flag |
| `get_required_documents` | Required documents for a claim type, with friendly labels |
| `file_claim` | File the claim — **only** with `customer_confirmed=true` |
| `get_claim_status` | List claims, or one claim's customer-safe status |

Guardrails enforced in code, not just the prompt:
- Verifies the policy before anything else; refuses to invent policy data.
- Never guesses licence, alcohol, commercial use, cause, date, garage or amounts —
  `file_claim` rejects missing values instead of filling them in.
- Shows a summary and files only after the customer says **yes**; the API refuses a
  filing whose `customer_confirmed` is not literally `true`.
- Never calculates, approves or rejects money — it quotes only numbers returned by a tool.
- Rejections are never shown before ops confirms: a claim in `REJECT_RECOMMENDED`
  is described as “under review”, and replies that say “rejected” are rewritten.
- Caps the tool steps per message (default 6, configurable) so one turn can't loop.
- **Every tool call is shown** in the panel's expandable “Activity log”.

### Setup

The key is read from the environment (never sent to the browser):

```powershell
$env:CLAIMDESK_LLM_API_KEY = "<your key>"   # or OPENAI_API_KEY / LLM_API_KEY
cd app
python start.py
```

| Env var | Default |
|---|---|
| `CLAIMDESK_LLM_API_KEY` | *(required — aliases `OPENAI_API_KEY`, `LLM_API_KEY`)* |
| `CLAIMDESK_LLM_BASE_URL` | `https://lpu-hack.ackodev.com/openai` |
| `CLAIMDESK_LLM_MODEL` | `vultr/glm-5.3` |
| `CLAIMDESK_ASSISTANT_MAX_TOOL_CALLS` | `6` |

Without a key the assistant shows a friendly “not set up yet” message; the normal
filing/tracking flows keep working.

### Assistant endpoints

**POST /api/assistant/chat** — one agent turn. Body: `{"session_id", "messages":[{"role","content"}, …]}`. Response: `{"reply", "tool_log":[{name, arguments, ok, result}], "tool_calls", "stopped"?}`.

**GET /api/assistant/status** — `{"configured": bool, "model"}` for the UI.

## What's done, what isn't

- [x] **Level 1** — customer app :3000 (file with policy+registration lookup, document checklist, estimate lines; track with a next-step banner first and a plain-words timeline; send missing documents), ops app :3001 (queue with status filter and waiting-longest sort, claim detail with policy/vehicle/documents/estimate/history, status changes and internal notes, full audit trail), one backend :8000, one SQLite database. Data survives restarts; reset restores the seed. Run in 2 commands.
- [x] **Level 2** — document check (B1), payout estimate (depreciation M-4 incl. age-based metal, zero-dep M-5, deductible M-3, IDV cap, theft, exact half-up rounding, full per-line breakdown), flags (B2), triage R1–R8 first-match-wins with the rule id and reason shown in ops, notifications to an outbox (B4, rejections never auto-messaged), SLA job S1–S3 (B5) that is idempotent for the same `now`, API contract (Part C). Customer PC7 flow: on an NCB advisory the customer can **go ahead** (normal triage continues, R6 skipped) or **withdraw**; ops has an explicit **Confirm rejection** action so no rejection reaches the customer unconfirmed. `python3 check_practice.py http://localhost:8000` → **7/7 claims match**; run-sla returns 3 actions on seed data (REMINDER CL-0111, AUTO_CLOSE CL-0113, SLA_BREACH CL-0115).
- [x] **Level 3** — filing assistant in the customer app (`3A`): tool-calling agent over the public API, policy verified first, one question at a time, summary + explicit yes before filing, no guessed fields, no money maths, unconfirmed rejections never shown, tool-step cap, and a visible tool-call log. Key read from the environment. `python test_assistant.py` → **25/25** offline checks (no LLM needed).

Also in the repo: `app/test_e2e.py` — 105 end-to-end API checks covering the full file → ops → customer loop, the missing-documents loop, estimate-line validation (no silently dropped amounts, ₹0 totals shown), persistence and reset, plus the Level 2 NCB continue/withdraw, rejection confirmation, outbox, SLA idempotency and `status_updated_at` rules. `app/test_rules.py` — 26 pure unit tests for the engine's limit cases (strict "more than", inclusive "within"/"at least", full-month car age, half-up rounding, zero-dep limit, first-match-wins). `app/test_assistant.py` — 25 offline tests for the Level 3 assistant's five tools, confirmation guard, customer-safe payload and rejection-wording guard (does not call the model).
