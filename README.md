# ClaimDesk

Car insurance claims for both sides of the counter: a customer app for filing and tracking a claim in plain words, an ops desk for working the queue, and one shared backend with the triage, payout and SLA automation from the ops playbook.

Project docs: [Product note](PRODUCT_NOTE.md) · [Decision log](DECISION-LOG.md) · [Test report](TEST-REPORT.md) · [Submission checklist](SUBMISSION.md) · [AI session logs](logs/README.md).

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
    subgraph Browser["Browser apps (static HTML/CSS/JS)"]
        C["Customer app :3000<br/>file · track · Ask ClaimDesk chat"]
        O["Ops app :3001<br/>queue · detail · audit · reset"]
    end
    subgraph OneProcess["python start.py — one process, all services"]
        Q["Static servers<br/>:3000 and :3001"]
        S["Backend API :8000<br/>stdlib http.server · JSON in/out"]
        AG["Agent loop<br/>backend/assistant.py"]
    end
    LLM["LLM gateway<br/>lpu-hack.ackodev.com<br/>model vultr/glm-5.3"]
    TOOLS["Five tools<br/>get_policy · list_garages<br/>get_required_documents<br/>file_claim · get_claim_status"]
    DB[("SQLite<br/>app/data/claimdesk.db")]
    SEED["2-student-kit/data/*.json<br/>policies · garages · seed claims"]

    C -- "GET /api/my/*, /api/policy-lookup" --> S
    C -- "POST /api/claims" --> S
    C -- "POST /api/assistant/chat" --> S
    O -- "GET /api/claims*, POST status/notes/reset" --> S
    JUDGE["judges' check_practice.py"] -- "reset · claims · run-sla" --> S

    S --> AG
    AG -- "messages + tool schemas" --> LLM
    LLM -- "tool_calls as JSON" --> AG
    AG --> TOOLS
    TOOLS -- "HTTP calls to the same public API" --> S

    S --> DB
    S -- "seed on first run + reset" --> SEED
```

**How the pieces talk**

- Both browser apps are static files served by `start.py`; all logic is JSON over HTTP to `:8000`.
- A claim filed at `:3000` is written once to `app/data/claimdesk.db`; the ops queue at `:3001` reads the same database, so it appears immediately. Customer tracking polls every 8 s.
- **Level 3:** the browser never calls the LLM. It posts to `/api/assistant/chat`; `assistant.py` runs the agent loop, calls the gateway with the key from the environment, and executes the model's chosen tools. Each tool makes a normal HTTP call back into the same `:8000` API, so an AI-filed claim passes through identical validation, triage and audit code. The agent has **no direct database access**.

| Part | Port | Serves |
|---|---|---|
| Customer app | 3000 | `app/customer/` — file a claim, track with next-step banner, send missing documents, Ask ClaimDesk assistant |
| Ops app | 3001 | `app/ops/` — queue with status filter + waiting-longest sort, claim detail, status changes, internal notes, audit trail, reset |
| Backend API | 8000 | `app/backend/` — all JSON endpoints, the triage engine (`rules.py`), SQLite persistence (`db.py`), the assistant (`assistant.py`) |
| SQLite | — | `app/data/claimdesk.db`, created and seeded on first run; reset restores the seed exactly |

## API documentation

Base URL: `http://localhost:8000` — JSON in, JSON out. Timestamps are IST, `YYYY-MM-DDTHH:MM:SS` with no timezone suffix. Errors return a 4xx/5xx status and `{"error": "..."}`.

### Endpoint index

| # | Method | Path | Used by |
|---|---|---|---|
| 1 | POST | `/api/admin/reset` | judges, ops reset button |
| 2 | POST | `/api/claims` | judges, customer app, assistant |
| 3 | POST | `/api/admin/run-sla` | judges |
| 4 | GET | `/api/meta` | customer + ops apps, assistant |
| 5 | GET | `/api/policy-lookup` | customer app, assistant |
| 6 | GET | `/api/my/claims` | customer app, assistant |
| 7 | GET | `/api/my/claims/{claim_id}` | customer app, assistant |
| 8 | POST | `/api/my/claims/{claim_id}/documents` | customer app |
| 9 | POST | `/api/my/claims/{claim_id}/decision` | customer app |
| 10 | GET | `/api/claims` | ops app |
| 11 | GET | `/api/claims/{claim_id}` | ops app |
| 12 | POST | `/api/claims/{claim_id}/status` | ops app |
| 13 | POST | `/api/claims/{claim_id}/notes` | ops app |
| 14 | POST | `/api/assistant/chat` | customer chat (Level 3) |
| 15 | GET | `/api/assistant/status` | customer chat (Level 3) |

### Contract endpoints (used by the judges' script)

#### 1. `POST /api/admin/reset`
- **What it does:** drops everything and restores exactly the seed data (`2-student-kit/data/seed_claims.json`).
- **Request body:** `{}`
- **Response:** `{"ok": true, "reset_to": "seed_claims.json"}`
- **Example:** `curl -X POST http://localhost:8000/api/admin/reset -H "Content-Type: application/json" -d "{}"`

#### 2. `POST /api/claims`
- **What it does:** files a claim and runs document check (B1), payout estimate, flags (B2), triage R1–R8 and notifications in one call. Registration is optional for the judges' claims; when `reg_no` is sent it is verified against the policy.
- **Request body:** `policy_no`, `claim_type` (`accident|theft|flood|glass`), `incident_date`, optional `reported_at`, `garage_id`, `description`, `declarations {driver_had_valid_licence, alcohol_involved, commercial_use, cause}`, `documents_submitted []`, `estimate [{item, part_type, amount_inr}]`, optional `claim_id`, `reg_no`, `idempotency_key`.
- **Response:** `{"claim_id", "status", "rule", "flags", "estimated_payable_inr", "missing_documents", "missing_document_labels", "notifications", "status_plain", "explanation", "decision_pending", "next_step"}`
- **Example:**
```json
// request
{"policy_no":"MP-1006","claim_type":"glass","incident_date":"2026-12-05","garage_id":"G-01",
 "description":"Stone cracked the windscreen.",
 "declarations":{"driver_had_valid_licence":true,"alcohol_involved":false,"commercial_use":false,"cause":"glass_damage"},
 "documents_submitted":["RC","REPAIR_ESTIMATE"],
 "estimate":[{"item":"Glass","part_type":"glass","amount_inr":11000}]}
// response
{"claim_id":"CL-0117","status":"DOCS_PENDING","rule":"R3","flags":[],"estimated_payable_inr":10000,
 "missing_documents":["PHOTOS"],"missing_document_labels":["Photos of the damage"],
 "notifications":["ACK","DOCS_MISSING"],"status_plain":"Waiting for documents",
 "explanation":"R3: missing PHOTOS -> DOCS_PENDING, payout estimate still shown","decision_pending":false}
```

#### 3. `POST /api/admin/run-sla`
- **What it does:** runs SLA rules S1–S3 as of `now` — reminders, auto-close of stale `DOCS_PENDING` claims, and an ops-lead breach alert. Persists and audits each action; idempotent for the same `(claim, action, now)`.
- **Request body:** `{"now": "2026-12-12T18:00:00"}`
- **Response:** `{"actions": [{"claim_id", "action": "REMINDER_SENT" | "AUTO_CLOSED" | "SLA_BREACH"}]}`
- **Example on seed data:** `{"actions":[{"claim_id":"CL-0111","action":"REMINDER_SENT"},{"claim_id":"CL-0113","action":"AUTO_CLOSED"},{"claim_id":"CL-0115","action":"SLA_BREACH"}]}` — a second identical call returns `{"actions":[]}`.

### Customer endpoints

#### 4. `GET /api/meta`
- **What it does:** form metadata and the single source of the document requirements.
- **Request body:** none.
- **Response:** `{"claim_types":[{value,label}], "causes":[{value,label}], "part_types":[…], "doc_requirements":{accident:[…],theft:[…],flood:[…],glass:[…]}, "doc_labels":{…}, "statuses":[…], "garages":[{garage_id,name,city,network}], "deductible_inr":1000}`
- **Example:** `GET http://localhost:8000/api/meta` → `{"deductible_inr":1000, "garages":[{"garage_id":"G-01","name":"Silk Board Motors","city":"Bengaluru","network":true}], …}`

#### 5. `GET /api/policy-lookup?policy_no=&reg_no=`
- **What it does:** identifies the policy and verifies the registration matches it (the registration check lives here, not in the filing endpoint).
- **Request body:** none (query string).
- **Response:** `{"policy": {policy_no, holder_first_name, city, make_model, reg_no, first_registration_date, idv_inr, start_date, end_date, zero_dep_addon, ncb_percent, base_od_premium_inr}}`; `404 {"error":"…"}` if either value is wrong.
- **Example:** `GET /api/policy-lookup?policy_no=MP-1006&reg_no=KA-03-LM-4321` → `{"policy":{"policy_no":"MP-1006","holder_first_name":"Neha","make_model":"Maruti Baleno","reg_no":"KA-03-LM-4321","zero_dep_addon":false,…}}`

#### 6. `GET /api/my/claims?policy_no=&reg_no=`
- **What it does:** the customer's claims, newest first, in plain words.
- **Response:** `{"policy":{…}, "claims":[{claim_id, claim_type, type_label, status, status_plain, incident_date, status_updated_at, estimate_total_inr, estimated_payable_inr, approved_amount_inr, missing_documents, waiting_days}]}`
- **Example:** `GET /api/my/claims?policy_no=MP-1006&reg_no=KA-03-LM-4321` → `{"claims":[{"claim_id":"CL-0104","status_plain":"Approved","estimate_total_inr":11000,"estimated_payable_inr":10000,…}], …}`

#### 7. `GET /api/my/claims/{claim_id}?policy_no=&reg_no=`
- **What it does:** the tracking page's data — plain status, the `next_step` banner, the customer-visible timeline, missing documents and the payout estimate.
- **Response:** `{"claim":{…, estimate_total_inr, status_plain}, "policy":{…}, "garage":{…}, "status_plain", "next_step":{level,title,body,items}, "payout_estimate_inr", "missing_document_labels":[…], "decision_pending", "events":[{ts,actor,type,title,detail,…}]}`
- **Example:** `GET /api/my/claims/CL-0104?policy_no=MP-1006&reg_no=KA-03-LM-4321` → `{"status_plain":"Approved","payout_estimate_inr":10000,"next_step":{"level":"info","title":"Good news: approved for ₹10,000",…}, "events":[…]}`

#### 8. `POST /api/my/claims/{claim_id}/documents`
- **What it does:** the customer sends missing documents. Only actually-missing codes are accepted, only while `DOCS_PENDING`, and only with matching policy + registration; the engine re-runs and the claim leaves `DOCS_PENDING` once nothing is missing.
- **Request body:** `{"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "documents": ["PHOTOS"]}`
- **Response:** the same shape as endpoint 7, refreshed.
- **Example:** `{"policy_no":"MP-1006","reg_no":"KA-03-LM-4321","documents":["PHOTOS"]}` → `{"status_plain":"Approved","payout_estimate_inr":…, …}`

#### 9. `POST /api/my/claims/{claim_id}/decision`
- **What it does:** the NCB advisory choice (PC7). `continue` carries on with normal triage (R6 skipped); `withdraw` closes the claim and protects the no-claim bonus.
- **Request body:** `{"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "decision": "continue"}` (`continue` or `withdraw`)
- **Response:** the same shape as endpoint 7, refreshed.
- **Example:** `{"…","decision":"withdraw"}` → `{"status_plain":"Withdrawn","payout_estimate_inr":null,…}`

### Ops endpoints

#### 10. `GET /api/claims?status=&sort=&q=`
- **What it does:** the ops queue.
- **Query:** `status` default `ALL` (or any status); `sort` = `waiting` (longest first, closed claims sink) or `newest`; `q` searches claim id, policy, holder, registration.
- **Response:** `{"claims":[{claim_id, policy_no, holder_first_name, reg_no, make_model, claim_type, type_label, status, status_label, status_plain, incident_date, status_updated_at, created_at, waiting_seconds, closed, estimate_total_inr, estimated_payable_inr, approved_amount_inr, missing_documents, garage_name, flags}], "status_counts":{…}}`
- **Example:** `GET /api/claims?status=DOCS_PENDING&sort=waiting` → `{"claims":[{"claim_id":"CL-0111","status":"DOCS_PENDING","waiting_seconds":…}], "status_counts":{"DOCS_PENDING":…}}`

#### 11. `GET /api/claims/{claim_id}`
- **What it does:** everything ops needs — claim, policy, vehicle, garage, documents, estimate lines, the engine decision (rule, reason, flags with reasons, payout breakdown, car age, zero-dep usage, NCB at stake) and the full audit trail including internal events.
- **Response:** `{"claim":{…}, "policy":{…}, "garage":{…}, "engine":{…}, "events":[…]}` (`engine` includes `rule_id`, `explanation`, `flags`, `breakdown`, `estimated_payable_inr`, `ncb_at_stake_inr`, `zero_dep_used`, `zero_dep_limit`, …)
- **Example:** `GET /api/claims/CL-0104` → `{"engine":{"rule_id":"R7","explanation":"R7: payout … <= Rs 25,000 and garage … is in the network -> FAST_TRACK_APPROVED","breakdown":[…]}, "events":[…], …}`

#### 12. `POST /api/claims/{claim_id}/status`
- **What it does:** ops changes the status, with an optional approved amount and note. Records a customer-visible "Update: …" event (and a separate internal note event); a no-op change is rejected.
- **Request body:** `{"status": "APPROVED", "approved_amount_inr": 11500, "note": "Verified with garage."}`
- **Response:** `{"ok": true, "claim_id": "CL-0117", "status": "APPROVED"}`
- **Example:** `{"status":"SETTLED","note":"Paid on 12 Dec."}` → `{"ok":true,"claim_id":"CL-0117","status":"SETTLED"}`

#### 13. `POST /api/claims/{claim_id}/notes`
- **What it does:** adds an internal note to the audit trail; never shown to the customer.
- **Request body:** `{"note": "Customer prefers cashless."}`
- **Response:** `{"ok": true}`
- **Example:** `{"note":"Call back after 5pm."}` → `{"ok":true}`

### Level 3 assistant endpoints

#### 14. `POST /api/assistant/chat`
- **What it does:** runs one agent turn. The server holds the API key, sends the conversation + five tool schemas to the model, executes any tool calls against the public API, and returns the reply plus a full tool log.
- **Request body:** `{"session_id": "cust-abc", "messages": [{"role": "user", "content": "…"}, …]}`
- **Response:** `{"reply", "tool_log": [{"name", "arguments", "ok", "result"}], "tool_calls", "stopped"?}`
- **Example:**
```json
// request
{"session_id":"demo","messages":[{"role":"user","content":"Verify policy MP-1006, registration KA-03-LM-4321"}]}
// response
{"reply":"Thanks, Neha! Your policy is verified… What type of claim…?","tool_calls":1,
 "tool_log":[{"name":"get_policy","ok":true,"arguments":{"policy_no":"MP-1006","reg_no":"KA-03-LM-4321"},"result":{…}}]}
```

#### 15. `GET /api/assistant/status`
- **What it does:** tells the UI whether a key is configured.
- **Response:** `{"configured": true, "model": "vultr/glm-5.3"}`
- **Example:** `GET /api/assistant/status` → `{"configured":true,"model":"vultr/glm-5.3"}`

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

## What's done, what isn't

- [x] **Level 1** — customer app :3000 (file with policy+registration lookup, document checklist, estimate lines; track with a next-step banner first and a plain-words timeline; send missing documents), ops app :3001 (queue with status filter and waiting-longest sort, claim detail with policy/vehicle/documents/estimate/history, status changes and internal notes, full audit trail), one backend :8000, one SQLite database. Data survives restarts; reset restores the seed. Run in 2 commands.
- [x] **Level 2** — document check (B1), payout estimate (depreciation M-4 incl. age-based metal, zero-dep M-5, deductible M-3, IDV cap, theft, exact half-up rounding, full per-line breakdown), flags (B2), triage R1–R8 first-match-wins with the rule id and reason shown in ops, notifications to an outbox (B4, rejections never auto-messaged), SLA job S1–S3 (B5) that is idempotent for the same `now`, API contract (Part C). Customer PC7 flow: on an NCB advisory the customer can **go ahead** (normal triage continues, R6 skipped) or **withdraw**; ops has an explicit **Confirm rejection** action so no rejection reaches the customer unconfirmed. `python3 check_practice.py http://localhost:8000` → **7/7 claims match**; run-sla returns 3 actions on seed data (REMINDER CL-0111, AUTO_CLOSE CL-0113, SLA_BREACH CL-0115).
- [x] **Level 3** — filing assistant in the customer app (`3A`): tool-calling agent over the public API, policy verified first, one question at a time, summary + explicit yes before filing, no guessed fields, no money maths, unconfirmed rejections never shown, tool-step cap, and a visible tool-call log. Key read from the environment. `python test_assistant.py` → **25/25** offline checks (no LLM needed).

Also in the repo: `app/test_e2e.py` — 105 end-to-end API checks covering the full file → ops → customer loop, the missing-documents loop, estimate-line validation (no silently dropped amounts, ₹0 totals shown), persistence and reset, plus the Level 2 NCB continue/withdraw, rejection confirmation, outbox, SLA idempotency and `status_updated_at` rules. `app/test_rules.py` — 26 pure unit tests for the engine's limit cases (strict "more than", inclusive "within"/"at least", full-month car age, half-up rounding, zero-dep limit, first-match-wins). `app/test_assistant.py` — 25 offline tests for the Level 3 assistant's five tools, confirmation guard, customer-safe payload and rejection-wording guard (does not call the model).
