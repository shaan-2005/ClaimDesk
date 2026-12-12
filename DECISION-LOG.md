# Decision log

Build day: 12 Dec 2026. Eight real choices and one change of course.

- **09:10** — I chose Python's standard library + SQLite over a web framework because the judges run `check_practice.py` on a fresh laptop; there must be no install step and one `python start.py` must start all three ports.
- **09:40** — I chose one shared backend and database over two separate services because a claim filed at `:3000` has to appear at `:3001` immediately, and the customer and ops views must never disagree about the same claim.
- **10:05** — I chose a full `events` audit trail with `customer` vs `internal` visibility over logging only status changes, because every change must be auditable while internal notes and unconfirmed rejections must never leak to the customer.
- **10:30** — I chose exact `Fraction`/`Decimal(ROUND_HALF_UP)` arithmetic over floats, because the rules round to the nearest rupee and Python's default banker's rounding would turn ₹0.50 into ₹0.
- **11:00** — I chose to return the fired rule id and a human-readable reason from the engine (`R2: exclusion — …`) instead of only a status, because an ops person must be able to justify a decision without reading the code.
- **11:35** — I chose an outbox table (B4) over sending real messages, and suppress rejection templates until a human clicks **Confirm rejection**, because the brief forbids telling a customer about a rejection that ops has not confirmed.
- **12:10** — I chose a `sla_runs(claim_id, action, now)` primary key over “check then insert”, because running the SLA job twice for the same `now` must be a no-op even if the request is retried.
- **12:40** — I changed course on missing documents: I briefly moved R3 ahead of R2 so an excludable claim would ask for papers first, then reverted it. The playbook says first-match R1→R8, and the written contract beats the friendlier flow; the rejection stays hidden until ops confirms it anyway.
- **14:20** — For Level 3 I chose a backend-proxied tool-calling agent over calling the model from the browser, because the API key must never reach the customer's page and the agent must act only through the five API tools, never SQLite. I also made the server — not the prompt — enforce the confirmation guard and the “no unconfirmed rejection” wording, because prompt instructions alone are not a guarantee.
