# ClaimDesk — submission

**Public GitHub repo:** https://github.com/shaan-2005/ClaimDesk (branch `main`)

ClaimDesk is two apps and one backend on one SQLite database: a customer app for
filing and tracking a claim, an ops desk for working the queue, and the Level 2
triage/payout/notification/SLA automation. Level 3 adds a tool-calling filing
assistant in the customer app.

## Deliverables checklist

| Required | Where | Status |
|---|---|---|
| Product note, one page (from the template) | [`PRODUCT_NOTE.md`](PRODUCT_NOTE.md) | ✅ |
| README: run in ≤3 commands, architecture diagram, API docs (method/path/body/response/example for every endpoint), Level 3 option | [`README.md`](README.md) | ✅ |
| Decision log, 5–8 timed lines | [`DECISION-LOG.md`](DECISION-LOG.md) — 8 lines, one is a change of course | ✅ |
| AI session logs, complete and unedited | [`logs/`](logs/) — `opencode-session-*.jsonl` (canonical) + `.md` (readable), exported by `tools/export_opencode_session.py` | ✅ |
| Test evidence | [`TEST-REPORT.md`](TEST-REPORT.md), [`logs/test-results.txt`](logs/test-results.txt) | ✅ |
| Live assistant evidence | [`logs/assistant-live-demo.md`](logs/assistant-live-demo.md) | ✅ |
| Public repo, code visible without login | https://github.com/shaan-2005/ClaimDesk | ✅ |
| Apps left running for judging | ports 3000 / 3001 / 8000 | ✅ |

## Run it (2 commands)

```powershell
cd app
python start.py
```

Then:

- Customer app — http://localhost:3000
- Ops app — http://localhost:3001
- Backend API — http://localhost:8000

Score the automation (optional third command, from the repo root):

```powershell
python 2-student-kit/check_practice.py http://localhost:8000
```

### Level 3 key

The assistant reads its key from the environment (never from the repo):

```powershell
$env:CLAIMDESK_LLM_API_KEY = "<key>"     # or OPENAI_API_KEY / LLM_API_KEY
```

Without it, the chat shows “not set up yet”; Levels 1 and 2 are unaffected.

## Demo credentials

| Policy | Registration | Holder / car |
|---|---|---|
| MP-1001 | KA-01-AB-1234 | Arjun — Hyundai i20 (zero-dep) |
| MP-1006 | KA-03-LM-4321 | Neha — Maruti Baleno |
| MP-1011 | GJ-01-WX-7788 | Manoj — Maruti Dzire |
| MP-1012 | KL-07-YZ-9900 | Divya — Honda Amaze |

## Level status

- **Level 1 — ship the app:** ✅ both apps on their own ports, shared backend + SQLite,
  data survives restart, reset restores the seed, run in 2 commands.
- **Level 2 — automate:** ✅ B1 documents, payout (M-4/M-5/M-3/M-2, exact half-up),
  B2 flags, R1–R8 first-match-wins with rule id + reason, B4 outbox (rejections not
  auto-sent), B5 SLA (idempotent per `now`), Part C API. `check_practice.py` → **7/7**.
- **Level 3 — agent (3A):** ✅ tool-calling filing assistant over the public API, policy
  verified first, one question at a time, summary + explicit yes, no guessed fields, no
  money maths, unconfirmed rejections hidden, tool-step cap, visible tool log.

## Before you submit (final pass)

- [ ] Run all four suites and refresh `logs/test-results.txt`:
      `test_rules.py`, `test_e2e.py`, `check_practice.py`, `test_assistant.py`.
- [ ] Refresh the AI session log **right before the deadline**:
      `python tools/export_opencode_session.py` (the current session is ongoing, so the
      export is a snapshot; re-run it at the end).
- [ ] Reset the demo data: `POST /api/admin/reset` (or the ops **Reset seed data** button).
- [ ] Open the repo URL in a private/incognito window and confirm the code is visible.
- [ ] Confirm the three ports are running.
- [ ] Submit the link to the final `main` commit (do **not** squash/rebase/force-push).

> The product note was frozen after the 11:30 cutoff; later thinking went into the
> decision log instead.
