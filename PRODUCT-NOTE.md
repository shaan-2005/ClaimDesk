# Product note: ClaimDesk (one page)

**Name:** Shaan

## 1. Who I'm building for

**The customer — Arjun, 34, at the garage after a minor accident.**
He has just cracked his rear bumper and is standing in a workshop doorway on his phone. He does not know whether filing is worth it: the repair is small, but a claim resets the no-claim bonus he has built up. He wants a straight answer in under a minute, not a form that makes him call a broker.

**The ops person — Meera, claims associate, 10:30 a.m. with a full queue.**
She has 60 claims, a mix of missing documents, early claims and rejections. For each one she needs to know *why* the system put it in front of her, what the payout is, and what she is allowed to tell the customer — without reading a rulebook or re-doing the maths.

The product is the counter between those two moments: Arjun sees what will happen before he commits; Meera sees the exact rule and reason behind every decision.

## 2. My bet

**Show the decision before the paperwork.**

A typical claim form asks for everything, then a human decides in the back office. ClaimDesk computes the payout, the flags and the triage rule at the moment of filing, and puts the answer where each person needs it:

- **Customer:** a plain-words payout estimate and, when the no-claim bonus is worth more than the claim, a real decision — *go ahead* or *withdraw* — before anything is submitted.
- **Ops:** the rule id and reason that produced the status (`R2: exclusion — cause is mechanical_breakdown`), the per-line payout breakdown, and the notification outbox — so the decision is explainable, not a black box.

You can see it on the customer tracking banner (payout vs NCB at stake) and on the ops claim detail (rule chip, flags, breakdown, outbox).

## 3. My two screens

**Customer — track a claim (`:3000`)**

```
┌──────────────────────────────────────────────────┐
│  Claim CL-0117        [ Your confirmation needed ]│
│                                                  │
│  ⚠  YOUR DECISION: is this claim worth filing?   │
│  This claim would pay about ₹3,300.              │
│  But it resets your no-claim bonus (≈ ₹3,825).   │
│  [ Go ahead with the claim ] [ Withdraw ]        │
│                                                  │
│  Payout estimate   Documents   Timeline           │
└──────────────────────────────────────────────────┘
```

**Most important thing:** the next-step banner at the top. It always answers “do I need to do something, and what?” before any detail.

**Ops — claim detail (`:3001`)**

```
┌──────────────────────────────────────────────────┐
│  CL-0118   Rejection recommended   [ Rejected ]  │
│  Rule R2   exclusion — cause is mechanical_…     │
│  Flags: EXCLUSION                                │
│  Gross ₹40,000 → depreciation −₹16,000           │
│  → deductible −₹1,000 → payout ₹0                │
│  Outbox: ACK only (no rejection message yet)     │
│  [ Confirm rejection — tells the customer ]      │
└──────────────────────────────────────────────────┘
```

**Most important thing:** the rule id + reason at the top of the engine card. Meera can justify the status and the payout in one look — and the rejection cannot reach the customer until she confirms it.

## 4. My assumptions

1. **Literal first-match order wins over “collect documents first”.** The playbook says R1→R8, first match wins, and it puts exclusions (R2) before missing documents (R3). So an excludable cause with a missing document is `REJECT_RECOMMENDED`, not `DOCS_PENDING`. The missing documents are still shown, and the rejection is held until ops confirms it. We tested the friendlier docs-first order and reverted it so the written contract stays exact.
2. **Theft ignores the repair estimate.** M-2 says theft pays IDV − deductible, so the estimate is used only for display; a theft claim therefore always reaches R4 (senior review).
3. **Zero-dep counts only claims that are already approved.** “First 2 approved claims in a policy year” means status `FAST_TRACK_APPROVED`, `APPROVED` or `SETTLED` with an incident date inside the policy period. A claim still in review does not use up the benefit.
