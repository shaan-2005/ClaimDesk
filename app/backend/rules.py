"""ClaimDesk rules engine.

Implements 2-student-kit/02-rules.docx:
  Part A: payout estimate (depreciation M-4, zero-dep M-5, deductible M-3, IDV M-2, theft M-2)
  Part B: required documents (B1), flags (B2), triage R1-R8 (B3), notification triggers (B4),
          SLA rules S1-S3 (B5)

Pure functions over plain dicts, so they are easy to test without a database.
Rule numbers are cited in comments so every decision can be explained.
"""
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction

# --- Constants from the rules -------------------------------------------------
DEDUCTIBLE_INR = 1000          # M-3
FAST_TRACK_LIMIT_INR = 25000   # R7
HIGH_VALUE_INR = 100000        # B2 HIGH_VALUE
TOTAL_LOSS_RATIO = 0.75        # B2 TOTAL_LOSS_CANDIDATE
EARLY_CLAIM_DAYS = 15          # B2 EARLY_CLAIM
LATE_INTIMATION_DAYS = 7       # B2 LATE_INTIMATION
DUPLICATE_DAYS = 3             # B2 DUPLICATE_SUSPECTED
ZERO_DEP_CLAIM_LIMIT = 2       # M-5

APPROVED_STATUSES = ("FAST_TRACK_APPROVED", "APPROVED", "SETTLED")   # M-5 "approved"
CLOSED_STATUSES = ("SETTLED", "REJECTED", "AUTO_CLOSED", "WITHDRAWN")  # for queue sorting

DOC_REQUIREMENTS = {           # B1
    "accident": ["RC", "DRIVING_LICENCE", "REPAIR_ESTIMATE", "PHOTOS"],
    "theft": ["RC", "DRIVING_LICENCE", "FIR", "BOTH_KEYS"],
    "flood": ["RC", "PHOTOS", "REPAIR_ESTIMATE"],
    "glass": ["RC", "PHOTOS", "REPAIR_ESTIMATE"],
}

DOC_LABELS = {
    "RC": "Registration certificate (RC)",
    "DRIVING_LICENCE": "Driving licence",
    "REPAIR_ESTIMATE": "Repair estimate from the garage",
    "PHOTOS": "Photos of the damage",
    "FIR": "FIR copy",
    "BOTH_KEYS": "Both car keys",
}

# M-4 depreciation by part type, in whole percent (metal is age-based, see
# metal_depreciation_percent). Percentages keep the arithmetic exact so the
# payout can be rounded half-up to the rupee (02-rules notes).
DEPRECIATION_PERCENT = {
    "plastic": 50, "rubber": 50, "fibreglass": 30,
    "glass": 0, "paint": 25, "labour": 0,
}

CLAIM_TYPES = {
    "accident": "Accident",
    "theft": "Theft",
    "flood": "Flood / natural calamity",
    "glass": "Glass damage",
}

PART_TYPES = ["metal", "plastic", "rubber", "fibreglass", "glass", "paint", "labour", "total"]

CAUSES = {
    "collision": "Collision or crash",
    "theft": "Theft",
    "fire": "Fire",
    "flood": "Flood or storm",
    "glass_damage": "Broken glass",
    "mechanical_breakdown": "Mechanical / electrical breakdown",
    "wear_and_tear": "Wear and tear",
    "other": "Something else",
}

EXCLUSION_CAUSES = {"mechanical_breakdown", "electrical_breakdown", "wear_and_tear"}  # M-6

# Plain-English status labels. CUSTOMER_PLAIN is what the customer is shown:
# REJECT_RECOMMENDED is deliberately shown as "Under review" because B4 forbids
# telling the customer about a rejection before a human confirms it.
STATUS_INFO = {
    "SUBMITTED": {"label": "Submitted", "customer_plain": "Submitted"},
    "DOCS_PENDING": {"label": "Waiting for documents", "customer_plain": "Waiting for documents"},
    "MANUAL_REVIEW": {"label": "Under review", "customer_plain": "Under review"},
    "SENIOR_REVIEW": {"label": "Senior team review", "customer_plain": "With our senior team"},
    "CUSTOMER_CONFIRMATION_PENDING": {"label": "Customer decision needed", "customer_plain": "Your confirmation needed"},
    "FAST_TRACK_APPROVED": {"label": "Approved (fast track)", "customer_plain": "Approved"},
    "APPROVED": {"label": "Approved", "customer_plain": "Approved"},
    "SETTLED": {"label": "Settled", "customer_plain": "Settled"},
    "REJECT_RECOMMENDED": {"label": "Rejection recommended", "customer_plain": "Under review"},
    "REJECTED": {"label": "Rejected", "customer_plain": "Rejected"},
    "AUTO_CLOSED": {"label": "Auto-closed", "customer_plain": "Closed automatically"},
    "WITHDRAWN": {"label": "Withdrawn by customer", "customer_plain": "Withdrawn"},
}
OPS_STATUSES = list(STATUS_INFO)

FLAG_REASONS = {
    "EARLY_CLAIM": "Incident happened less than 15 days after the policy started",
    "LATE_INTIMATION": "Claim reported more than 7 days after the incident",
    "DUPLICATE_SUSPECTED": "Another claim on this policy has an incident date within 3 days",
    "TOTAL_LOSS_CANDIDATE": "Repair estimate is more than 75% of the car's IDV",
    "HIGH_VALUE": "Estimated payout is more than Rs 1,00,000",
    "ZERO_DEP_EXHAUSTED": "Zero-dep benefit already used on 2 approved claims this policy year",
    "NCB_ADVISORY": "No-claim bonus at stake is more than the payout",
    "POLICY_INACTIVE": "Policy was not active on the incident date",
    "EXCLUSION": "Claim falls under a policy exclusion",
}


def parse_ts(value):
    """Parse an IST timestamp like 2026-12-12T18:00:00 (naive, no suffix)."""
    if not value:
        return None
    return datetime.fromisoformat(str(value))


def normalize_reg(reg_no):
    """Compare registrations loosely: upper-case, ignore spaces and dashes."""
    return (reg_no or "").upper().replace(" ", "").replace("-", "")


def car_age_months(first_registration_date, incident_date):
    """Full months from first registration to incident. A month counts only
    when its day-of-month has been reached (02-rules, M-4)."""
    d1 = date.fromisoformat(first_registration_date)
    d2 = date.fromisoformat(incident_date)
    months = (d2.year - d1.year) * 12 + (d2.month - d1.month)
    if d2.day < d1.day:
        months -= 1
    return max(months, 0)


def metal_depreciation_percent(months):
    """M-4 metal depreciation table by car age in full months (whole percent)."""
    if months <= 6:
        return 0
    if months <= 12:
        return 5
    if months <= 24:
        return 10
    if months <= 36:
        return 15
    if months <= 48:
        return 25
    if months <= 60:
        return 35
    return 40


def round_half_up(value):
    """Round to the nearest rupee, halves up (02-rules notes).

    Uses exact Decimal arithmetic so 0.5 always rounds away from zero, unlike
    Python's bank-rounding round()."""
    if isinstance(value, Fraction):
        d = Decimal(value.numerator) / Decimal(value.denominator)
    else:
        d = Decimal(value)
    return int(d.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _clamp_payout(amount, idv_inr):
    """Payout estimate rule: between Rs 0 and the IDV (02-rules, Part A)."""
    return max(0, min(round_half_up(amount), int(idv_inr)))


def evaluate_claim(policy, claim, all_claims, skip_ncb=False):
    """Compute everything the engine decides about one claim.

    policy:     dict from policies.json (with nested "vehicle")
    claim:      claim dict (same shape as practice_claims.json)
    all_claims: every claim in the database (for duplicate / zero-dep checks)
    skip_ncb:   True when the customer already chose to go ahead on an NCB
                advisory, so R6 must not send it back to the same question.
    Returns dict with status, rule, reason, flags, estimated_payable_inr,
    missing_documents, notifications, breakdown and supporting numbers.
    """
    claim_type = claim["claim_type"]
    declarations = claim.get("declarations") or {}
    cause = declarations.get("cause")
    incident = date.fromisoformat(claim["incident_date"])
    policy_start = date.fromisoformat(policy["start_date"])
    policy_end = date.fromisoformat(policy["end_date"])
    vehicle = policy.get("vehicle") or {
        # policies stored in SQLite are flat; kit JSON nests them under "vehicle"
        "make_model": policy.get("make_model"),
        "reg_no": policy.get("reg_no"),
        "first_registration_date": policy.get("first_registration_date"),
    }
    idv = int(policy["idv_inr"])

    # B1: which required documents are missing
    submitted = set(claim.get("documents_submitted") or [])
    required = DOC_REQUIREMENTS.get(claim_type, [])
    missing_documents = [d for d in required if d not in submitted]

    # Other claims on the same policy (for duplicate + zero-dep checks)
    others = [c for c in all_claims
              if c.get("claim_id") != claim.get("claim_id")
              and c.get("policy_no") == policy["policy_no"]]
    approved_this_year = [
        c for c in others
        if c.get("status") in APPROVED_STATUSES
        and policy_start <= date.fromisoformat(c["incident_date"]) <= policy_end
    ]

    # B2 flags, computed on every claim, in playbook order
    flags = []
    days_since_start = (incident - policy_start).days
    if 0 <= days_since_start < EARLY_CLAIM_DAYS:
        flags.append("EARLY_CLAIM")
    reported = parse_ts(claim.get("reported_at"))
    if reported and (reported.date() - incident).days > LATE_INTIMATION_DAYS:
        flags.append("LATE_INTIMATION")
    if any(abs((date.fromisoformat(c["incident_date"]) - incident).days) <= DUPLICATE_DAYS
           and c.get("status") not in ("REJECTED", "AUTO_CLOSED")
           for c in others):
        flags.append("DUPLICATE_SUSPECTED")

    gross = sum(int(line.get("amount_inr") or 0) for line in (claim.get("estimate") or []))

    # Payout estimate (Part A). Zero-dep applies only for the first 2 approved
    # claims in the policy year (M-5). Arithmetic is exact (Fraction) and the
    # final rupee amount is rounded half-up (02-rules notes).
    zero_dep_applies = bool(policy.get("zero_dep_addon")) and len(approved_this_year) < ZERO_DEP_CLAIM_LIMIT
    age = car_age_months(vehicle.get("first_registration_date"), claim["incident_date"])
    breakdown = {
        "lines": [], "gross_inr": gross, "deductible_inr": DEDUCTIBLE_INR,
        "idv_inr": idv, "zero_dep_applied": zero_dep_applies,
        "car_age_months": age, "depreciation_inr": 0,
    }
    if claim_type == "theft":
        payout = _clamp_payout(idv - DEDUCTIBLE_INR, idv)   # M-2: IDV minus deductible
        breakdown["lines"] = [{
            "item": "Total loss / theft settlement", "part_type": "total",
            "amount_inr": idv, "depreciation_percent": 0, "depreciated_inr": idv,
        }]
        breakdown["payout_before_cap_inr"] = idv - DEDUCTIBLE_INR
        breakdown["estimated_payable_inr"] = payout
        car_age_out = None
    else:
        after_dep = Fraction(0)
        dep_total = Fraction(0)
        for line in (claim.get("estimate") or []):
            amount = int(line.get("amount_inr") or 0)
            part_type = (line.get("part_type") or "").lower()
            if zero_dep_applies:
                pct = 0
            elif part_type == "metal":
                pct = metal_depreciation_percent(age)
            else:
                pct = DEPRECIATION_PERCENT.get(part_type, 0)
            kept = Fraction(amount * (100 - pct), 100)
            after_dep += kept
            dep_total += amount - kept
            breakdown["lines"].append({
                "item": line.get("item", ""), "part_type": part_type,
                "amount_inr": amount, "depreciation_percent": pct,
                "depreciated_inr": round_half_up(kept),
            })
        payout = _clamp_payout(after_dep - DEDUCTIBLE_INR, idv)
        breakdown["depreciation_inr"] = round_half_up(dep_total)
        breakdown["payout_before_cap_inr"] = round_half_up(after_dep - DEDUCTIBLE_INR)
        breakdown["estimated_payable_inr"] = payout
        car_age_out = age

    if claim_type != "theft" and gross * 4 > idv * 3:      # >75% of IDV
        flags.append("TOTAL_LOSS_CANDIDATE")
    if payout > HIGH_VALUE_INR:
        flags.append("HIGH_VALUE")
    if policy.get("zero_dep_addon") and len(approved_this_year) >= ZERO_DEP_CLAIM_LIMIT:
        flags.append("ZERO_DEP_EXHAUSTED")

    # M-9: NCB at stake = ncb_percent x base OD premium, nearest rupee (half-up)
    ncb_stake = round_half_up(Fraction(policy["ncb_percent"] * policy["base_od_premium_inr"], 100))

    # B3 triage: first matching rule wins
    network = bool(policy.get("_garage_network"))
    garage_id = claim.get("garage_id")

    def triage():
        if not (policy_start <= incident <= policy_end):                      # R1 (M-7)
            flags.append("POLICY_INACTIVE")
            return ("REJECT_RECOMMENDED", 0, "R1",
                    f"incident {incident.isoformat()} is outside the policy period "
                    f"{policy_start.isoformat()} to {policy_end.isoformat()} -> reject recommended "
                    "(POLICY_INACTIVE)")
        exclusions = []
        if declarations.get("driver_had_valid_licence") is False:
            exclusions.append("driver had no valid licence")
        if declarations.get("alcohol_involved"):
            exclusions.append("alcohol involved")
        if declarations.get("commercial_use"):
            exclusions.append("commercial use")
        if cause in EXCLUSION_CAUSES:
            exclusions.append(f"cause is {cause}")
        if exclusions:                                                        # R2 (M-6)
            flags.append("EXCLUSION")
            return ("REJECT_RECOMMENDED", 0, "R2",
                    "exclusion - " + "; ".join(exclusions) + " -> reject recommended (EXCLUSION)")
        if missing_documents:                                                 # R3 (B1)
            return ("DOCS_PENDING", payout, "R3",
                    "missing " + ", ".join(missing_documents) + " -> DOCS_PENDING, payout estimate still shown")
        if claim_type == "theft" or "TOTAL_LOSS_CANDIDATE" in flags or "HIGH_VALUE" in flags:  # R4
            return ("SENIOR_REVIEW", payout, "R4",
                    ("theft" if claim_type == "theft" else
                     "total-loss candidate" if "TOTAL_LOSS_CANDIDATE" in flags
                     else "high value") + " -> SENIOR_REVIEW")
        if "EARLY_CLAIM" in flags or "LATE_INTIMATION" in flags or "DUPLICATE_SUSPECTED" in flags:  # R5
            reason = next(f for f in ("EARLY_CLAIM", "LATE_INTIMATION", "DUPLICATE_SUSPECTED") if f in flags)
            return ("MANUAL_REVIEW", payout, "R5", f"{reason} -> MANUAL_REVIEW")
        if not skip_ncb and ncb_stake > 0 and payout < ncb_stake:            # R6 (M-9)
            flags.append("NCB_ADVISORY")
            return ("CUSTOMER_CONFIRMATION_PENDING", payout, "R6",
                    f"payout Rs {payout:,} is less than the no-claim bonus at stake "
                    f"(Rs {ncb_stake:,}) -> ask the customer (NCB_ADVISORY)")
        if payout <= FAST_TRACK_LIMIT_INR and network:                        # R7
            return ("FAST_TRACK_APPROVED", payout, "R7",
                    f"payout Rs {payout:,} <= Rs {FAST_TRACK_LIMIT_INR:,} and garage "
                    f"{garage_id} is in the network -> FAST_TRACK_APPROVED")
        return ("MANUAL_REVIEW", payout, "R8",                               # R8
                f"payout Rs {payout:,} is above the fast-track limit or garage is out of network "
                "-> MANUAL_REVIEW")

    status, payout, rule, reason = triage()
    explanation = f"{rule}: {reason}"
    breakdown["estimated_payable_inr"] = payout

    # B4 notifications: an outbox template per event. Rejections are never messaged.
    notifications = ["ACK"]
    if status == "DOCS_PENDING":
        notifications.append("DOCS_MISSING")
    elif status == "FAST_TRACK_APPROVED":
        notifications.append("APPROVED")
    elif status == "CUSTOMER_CONFIRMATION_PENDING":
        notifications.append("NCB_ADVISORY")

    return {
        "status": status,
        "rule": rule,
        "reason": reason,
        "flags": flags,
        "estimated_payable_inr": payout,
        "missing_documents": missing_documents,
        "notifications": notifications,
        "explanation": explanation,
        "breakdown": breakdown,
        "gross_estimate_inr": gross,
        "ncb_stake_inr": ncb_stake,
        "approved_claims_this_year": len(approved_this_year),
        "car_age_months": car_age_out,
    }


# --- SLA job (B5) -------------------------------------------------------------

REMINDER_MIN_HOURS = 72       # S1
AUTO_CLOSE_DAYS = 15          # S2
BREACH_HOURS = 48             # S3
MAX_REMINDERS = 3


def compute_sla_actions(claims, now):
    """Return the actions the SLA job should take for `now` (a datetime).

    Pure: returns a list of {"claim": claim_dict, "action": REMINDER_SENT |
    AUTO_CLOSED | SLA_BREACH}. The caller applies the side effects.
    """
    actions = []
    for claim in claims:
        status = claim.get("status")
        updated = parse_ts(claim.get("status_updated_at"))
        if not updated:
            continue
        if status == "DOCS_PENDING":
            reminders = int(claim.get("reminders_sent") or 0)
            last_contact = parse_ts(claim.get("last_reminder_at")) or updated
            hours_since_contact = (now - last_contact).total_seconds() / 3600
            if reminders < MAX_REMINDERS and hours_since_contact >= REMINDER_MIN_HOURS:   # S1
                actions.append({"claim": claim, "action": "REMINDER_SENT"})
            elif reminders >= MAX_REMINDERS and (now - updated).days >= AUTO_CLOSE_DAYS:  # S2
                actions.append({"claim": claim, "action": "AUTO_CLOSED"})
        elif status in ("MANUAL_REVIEW", "SENIOR_REVIEW"):
            if (now - updated).total_seconds() / 3600 > BREACH_HOURS:                     # S3
                actions.append({"claim": claim, "action": "SLA_BREACH"})
    actions.sort(key=lambda a: a["claim"]["claim_id"])
    return actions


# --- Customer-facing wording --------------------------------------------------

def customer_next_step(policy, claim, garage, engine):
    """What the customer should see FIRST on the tracking page: do they need to
    do anything? Returns {"level": "action"|"info"|"done", "title", "body", "items"}."""
    status = claim["status"]
    missing = engine["missing_documents"]
    # An ops-set approved amount wins, and Rs 0 is a real answer: it must be
    # shown, not silently replaced by the engine's estimate.
    payout = claim.get("approved_amount_inr")
    if payout is None:
        payout = engine["estimated_payable_inr"] or 0
    payout = int(payout)
    garage_name = (garage or {}).get("name") if garage else None
    network = bool((garage or {}).get("network"))

    if status == "DOCS_PENDING" and missing:
        return {
            "level": "action",
            "title": "Action needed: please send us your documents",
            "body": "Your claim is ready, it is only waiting for these documents. "
                    "You can still get your car repaired in the meantime.",
            "items": [f"{DOC_LABELS.get(d, d)}" for d in missing],
        }
    if status == "CUSTOMER_CONFIRMATION_PENDING":
        return {
            "level": "action",
            "title": "Your decision: is this claim worth filing?",
            "body": f"This claim would pay about Rs {payout:,}. But claiming it resets your "
                    f"no-claim bonus, which is worth about Rs {engine['ncb_stake_inr']:,} off "
                    "next year's premium. Tell us whether to go ahead - until then nothing changes.",
            "items": [],
        }
    if status == "WITHDRAWN":
        return {
            "level": "done",
            "title": "You withdrew this claim",
            "body": "Nothing more will happen with this claim and your no-claim bonus is "
                    "not affected. You can file a new claim whenever you need to.",
            "items": [],
        }
    if status == "AUTO_CLOSED":
        return {
            "level": "action",
            "title": "This claim was closed automatically",
            "body": "We did not receive your documents in time, so the claim was closed. "
                    "Contact us and we will reopen it - your documents may still arrive.",
            "items": [],
        }
    if status in ("FAST_TRACK_APPROVED", "APPROVED"):
        cashless = "cashless at this garage" if network else "reimbursed after you pay the garage"
        return {
            "level": "info",
            "title": f"Good news: approved for Rs {payout:,}",
            "body": f"Nothing is needed from you right now. Take the car to {garage_name or 'your garage'}; "
                    f"the payout will be {cashless}. We'll update this page when it is settled.",
            "items": [],
        }
    if status == "SETTLED":
        return {
            "level": "done",
            "title": f"All done: Rs {payout:,} settled",
            "body": "This claim is complete and nothing more is needed from you.",
            "items": [],
        }
    if status == "REJECTED":
        return {
            "level": "done",
            "title": "This claim was rejected",
            "body": "Our team reviewed the claim and it falls outside what the policy covers. "
                    "If something looks wrong, contact us and we will look again.",
            "items": [],
        }
    if status == "REJECT_RECOMMENDED":
        # B4: a human must confirm a rejection before the customer is told,
        # so this stays neutral until ops decides.
        return {
            "level": "info",
            "title": "Nothing to do right now",
            "body": "Our claims team is reviewing a detail of this claim. "
                    "We'll update this page as soon as there is a decision.",
            "items": [],
        }
    # SUBMITTED, MANUAL_REVIEW, SENIOR_REVIEW
    return {
        "level": "info",
        "title": "Nothing to do right now",
        "body": "Your claim is with our claims team. You don't need to call or follow up - "
                "any update will appear on this page.",
        "items": [],
    }
