# Test report

All results below are reproducible. The raw captured output is in
[`logs/test-results.txt`](logs/test-results.txt).

## Summary

| Suite | Checks | Result | What it covers |
|---|---|---|---|
| `app/test_rules.py` | 26 | **OK (26/26)** | Engine limit cases: strict “more than”, inclusive “within”/“at least”, full-month car age, depreciation boundaries, half-up rounding, zero-dep 2-claim limit, theft, IDV cap, first-match-wins |
| `app/test_e2e.py` | 105 | **105 passed, 0 failed** | Full file → ops → customer loop, missing-documents loop, estimate-line validation (no silently dropped amounts, ₹0 totals shown), persistence + reset, NCB continue/withdraw, rejection confirmation, outbox, SLA idempotency, `status_updated_at` semantics |
| `2-student-kit/check_practice.py` | 7 claims | **7/7 claims match** | The judges' contract endpoint on the 7 practice claims after a reset |
| `app/test_assistant.py` | 25 | **25 passed, 0 failed** | Level 3 tools, confirmation guard, customer-safe payload, rejection-wording guard, argument parsing (no LLM key needed) |

Environment: **Python 3.13.2**, Windows. The commit and timestamp are recorded at the
top of `logs/test-results.txt`.

## Reproduce

Start the app first (`cd app` then `python start.py`), then from `app/`:

```powershell
python test_rules.py
python test_e2e.py
python ..\2-student-kit\check_practice.py http://127.0.0.1:8000
python test_assistant.py
```

`test_e2e.py` and `test_assistant.py` reset the database to seed at the start and end.
The Level 2 and Level 1 checks do not need the LLM key; only the live assistant chat does.

## What the checks prove

- **Money is exact.** Payouts use `Fraction`/`Decimal(ROUND_HALF_UP)`; “more than” is
  strict and “within” / “at least” are inclusive.
- **Order is literal.** Triage is first-match R1→R8, with the rule id and reason returned.
- **The customer never sees internals.** Internal notes and an unconfirmed rejection are
  not in customer payloads; a rejection only reaches the customer after ops confirms.
- **SLA is idempotent.** Running the same `now` twice returns no duplicate actions.
- **Data survives restarts, reset restores the seed.**
- **The Level 3 agent is grounded.** It files only through the API, only after
  `customer_confirmed=true`, and never computes money or shows an unconfirmed rejection.

## Manual smoke test (Level 1 “done when”)

- [x] Customer app `:3000`, ops app `:3001`, backend `:8000` each running.
- [x] A claim filed in the customer app appears in the ops queue.
- [x] An ops status change appears on the customer tracking timeline.
- [x] Data survives a restart; reset returns to 13 seed claims / 8 open.
- [x] README run steps are two commands.

See [`logs/assistant-live-demo.md`](logs/assistant-live-demo.md) for a real Level 3
conversation that filed `CL-0117` and read it back from the API.
