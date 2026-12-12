# Level 3 assistant — live demo (evidence)

A real conversation through `POST /api/assistant/chat` with the configured model
(`vultr/glm-5.3`), session `live-2`, starting from a fresh database. The agent
verified the policy, asked one question at a time, showed a summary and filed only
after an explicit **yes**. Nothing was hard-coded; every fact and the filing came
from the five tools.

## Conversation

**User:** Hi, I need to file a claim. My policy is MP-1006 and registration is KA-03-LM-4321.

- 🔧 `get_policy` → ok (Neha · Maruti Baleno · KA-03-LM-4321)
- **Assistant:** “Thanks, Neha! Your policy is verified for your Maruti Baleno (KA-03-LM-4321), valid until 30 June 2027. What type of claim would you like to file — accident, theft, flood, or glass damage?”

**User:** Glass damage. A stone hit the windscreen and cracked it.

- 🔧 `get_required_documents` → ok (RC, Photos, Repair estimate)
- **Assistant:** lists the three documents, then asks for the incident date.

**User:** It happened on 5 December 2026.

- 🔧 `list_garages` → ok (10 network, 1 out-of-network)
- **Assistant:** shows nearby garages (cashless vs reimbursement) and asks which one.

**User:** I want to use G-01, Silk Board Motors.

- **Assistant:** confirms the cashless garage, then asks: valid driving licence?

**User:** The cause is glass damage.

- **Assistant:** notes the cause, but does **not** skip the licence question — asks again.

**User:** Yes, I had a valid driving licence.

**User:** No, alcohol was not involved.

**User:** No, it is not for commercial use.

**User:** I have the RC and photos of the damage, and the repair estimate from the garage.

**User:** Glass 3500 and labour 800.

- **Assistant:** shows the full summary (policy/car, type, date, cause, garage, declarations,
  documents, estimate ₹3,500 + ₹800) and asks **“Shall I file this?”**

**User:** Yes, please file it.

- 🔧 `file_claim` → ok · **CL-0117** · status “Your confirmation needed” · payout ₹3,300
- **Assistant:** “Your claim has been filed — claim ID CL-0117. … the estimated payout is about
  **₹3,300**, but claiming it would reset your no-claim bonus, worth about **₹4,000** … would you
  like to proceed, or withdraw and keep your no-claim bonus?”

## Verification of the filed claim (read back from the API)

```
GET /api/my/claims/CL-0117?policy_no=MP-1006&reg_no=KA-03-LM-4321
  claim_id         : CL-0117
  claim_type       : glass
  status_plain     : Your confirmation needed
  estimate lines   : [{'item': 'Windscreen glass', 'part_type': 'glass', 'amount_inr': 3500},
                      {'item': 'Labour', 'part_type': 'labour', 'amount_inr': 800}]
  estimate_total   : 4300
  payout_estimate  : 3300
  missing docs     : []          # RC, photos and estimate were supplied
```

The agent quoted ₹3,300 and ₹4,000 only because the API returned those numbers; it
performed no arithmetic itself. The database was reset to the seed afterwards.

## What this demonstrates

- Policy verified before anything else.
- One question at a time; no invented declarations, dates, garage or amounts.
- A summary and an explicit “yes” before `file_claim`.
- Money quoted only from tool output.
- A human decision (NCB continue/withdraw) surfaced, not decided by the agent.
