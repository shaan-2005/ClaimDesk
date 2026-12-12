"""Unit tests for the Level 2 rules engine, focused on the boundary cases the
playbook calls out ("more than" strict, "within"/"at least" inclusive, full
months, round half up, zero-dep after 2 approvals, first-match-wins).

Run:  python app/test_rules.py
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

import rules  # noqa: E402


def policy(**over):
    p = {
        "policy_no": "MP-TEST", "holder_first_name": "Test", "city": "Test",
        "make_model": "Test", "reg_no": "KA-00-TEST-0001",
        "first_registration_date": "2023-01-01",
        "idv_inr": 500000, "start_date": "2026-01-01", "end_date": "2026-12-31",
        "zero_dep_addon": False, "ncb_percent": 0, "base_od_premium_inr": 10000,
        "vehicle": {"make_model": "Test", "reg_no": "KA-00-TEST-0001",
                    "first_registration_date": "2023-01-01"},
        "_garage_network": True,
    }
    p.update(over)
    return p


def claim(**over):
    c = {
        "claim_id": "T-1", "policy_no": "MP-TEST", "claim_type": "accident",
        "incident_date": "2026-06-01", "reported_at": "2026-06-01T10:00:00",
        "garage_id": "G-01",
        "declarations": {"driver_had_valid_licence": True, "alcohol_involved": False,
                         "commercial_use": False, "cause": "collision"},
        "documents_submitted": ["RC", "DRIVING_LICENCE", "REPAIR_ESTIMATE", "PHOTOS"],
        "estimate": [{"item": "Bumper", "part_type": "plastic", "amount_inr": 3000}],
    }
    c.update(over)
    return c


def run(c=None, p=None, others=None, skip_ncb=False):
    return rules.evaluate_claim(p or policy(), c or claim(), others or [], skip_ncb=skip_ncb)


class TestRoundingAndAge(unittest.TestCase):
    def test_round_half_up(self):
        from fractions import Fraction
        self.assertEqual(rules.round_half_up(Fraction(1, 2)), 1)
        self.assertEqual(rules.round_half_up(Fraction(3, 2)), 2)
        self.assertEqual(rules.round_half_up(Fraction(5, 2)), 3)   # banker's would give 2
        self.assertEqual(rules.round_half_up(Fraction(49, 100)), 0)
        self.assertEqual(rules.round_half_up(Fraction(-3, 2)), -2)  # halves away from zero

    def test_car_age_needs_full_months(self):
        self.assertEqual(rules.car_age_months("2024-01-10", "2024-02-09"), 0)
        self.assertEqual(rules.car_age_months("2024-01-10", "2024-02-10"), 1)
        self.assertEqual(rules.car_age_months("2023-01-01", "2026-01-01"), 36)
        self.assertEqual(rules.car_age_months("2023-01-01", "2025-12-31"), 35)

    def test_metal_percent_boundaries(self):
        cases = {0: 0, 6: 0, 7: 5, 12: 5, 13: 10, 24: 10, 25: 15, 36: 15,
                 37: 25, 48: 25, 49: 35, 60: 35, 61: 40}
        for months, pct in cases.items():
            self.assertEqual(rules.metal_depreciation_percent(months), pct, months)


class TestPayout(unittest.TestCase):
    def test_basic_depreciation_and_deductible(self):
        out = run()                       # plastic 3000 * 50% = 1500, -1000
        self.assertEqual(out["estimated_payable_inr"], 500)
        self.assertEqual(out["breakdown"]["gross_inr"], 3000)
        self.assertEqual(out["breakdown"]["depreciation_inr"], 1500)
        self.assertEqual(out["breakdown"]["deductible_inr"], 1000)

    def test_half_rupee_rounds_up(self):
        # plastic 2001 -> 1000.5 after 50%, -1000 = 0.5 -> 1 (not banker's 0)
        out = run(claim(estimate=[{"item": "Trim", "part_type": "plastic",
                                   "amount_inr": 2001}]))
        self.assertEqual(out["estimated_payable_inr"], 1)

    def test_payout_cannot_go_below_zero(self):
        out = run(claim(estimate=[{"item": "Clip", "part_type": "plastic",
                                   "amount_inr": 1000}]))
        self.assertEqual(out["estimated_payable_inr"], 0)

    def test_payout_is_capped_at_idv(self):
        out = run(claim(claim_type="glass", documents_submitted=["RC", "PHOTOS", "REPAIR_ESTIMATE"],
                        estimate=[{"item": "Glass", "part_type": "glass",
                                   "amount_inr": 600000}]))
        self.assertEqual(out["estimated_payable_inr"], 500000)

    def test_theft_is_idv_minus_deductible(self):
        out = run(claim(claim_type="theft",
                        documents_submitted=["RC", "DRIVING_LICENCE", "FIR", "BOTH_KEYS"],
                        estimate=[{"item": "Vehicle", "part_type": "total",
                                   "amount_inr": 500000}]))
        self.assertEqual(out["estimated_payable_inr"], 499000)
        self.assertEqual(out["status"], "SENIOR_REVIEW")

    def test_zero_dep_applies_to_first_two_approved(self):
        out = run(p=policy(zero_dep_addon=True))
        self.assertTrue(out["breakdown"]["zero_dep_applied"])
        self.assertEqual(out["estimated_payable_inr"], 2000)   # 3000 - 1000, no depreciation

    def test_zero_dep_exhausted_after_two_approved(self):
        others = [claim(claim_id="A-1", status="APPROVED", incident_date="2026-03-01"),
                  claim(claim_id="A-2", status="SETTLED", incident_date="2026-04-01")]
        out = run(p=policy(zero_dep_addon=True), others=others)
        self.assertFalse(out["breakdown"]["zero_dep_applied"])
        self.assertIn("ZERO_DEP_EXHAUSTED", out["flags"])
        self.assertEqual(out["estimated_payable_inr"], 500)    # depreciation applies again

    def test_ncb_stake_rounds_half_up(self):
        out = run(p=policy(ncb_percent=15, base_od_premium_inr=10010))  # 1501.5
        self.assertEqual(out["ncb_stake_inr"], 1502)


class TestFlagsAndTriage(unittest.TestCase):
    def test_early_claim_boundary_is_strictly_under_15_days(self):
        self.assertIn("EARLY_CLAIM", run(claim(incident_date="2026-01-15"))["flags"])   # 14 days
        self.assertNotIn("EARLY_CLAIM", run(claim(incident_date="2026-01-16"))["flags"])  # 15 days

    def test_late_intimation_is_more_than_7_days(self):
        self.assertNotIn("LATE_INTIMATION", run(claim(incident_date="2026-06-01",
                                                      reported_at="2026-06-08T10:00:00"))["flags"])
        self.assertIn("LATE_INTIMATION", run(claim(incident_date="2026-06-01",
                                                   reported_at="2026-06-09T00:01:00"))["flags"])

    def test_duplicate_is_within_3_days_inclusive(self):
        others = [claim(claim_id="D-1", status="MANUAL_REVIEW", incident_date="2026-06-04")]
        self.assertIn("DUPLICATE_SUSPECTED", run(others=others)["flags"])
        others = [claim(claim_id="D-1", status="MANUAL_REVIEW", incident_date="2026-06-05")]
        self.assertNotIn("DUPLICATE_SUSPECTED", run(others=others)["flags"])

    def test_rejected_and_auto_closed_do_not_count_as_duplicates(self):
        for status in ("REJECTED", "AUTO_CLOSED"):
            others = [claim(claim_id="D-2", status=status, incident_date="2026-06-02")]
            self.assertNotIn("DUPLICATE_SUSPECTED", run(others=others)["flags"], status)

    def test_R1_policy_inactive(self):
        out = run(claim(incident_date="2025-12-31"))
        self.assertEqual((out["status"], out["rule"], out["estimated_payable_inr"]),
                         ("REJECT_RECOMMENDED", "R1", 0))
        self.assertIn("POLICY_INACTIVE", out["flags"])

    def test_R2_exclusion(self):
        out = run(claim(declarations={"driver_had_valid_licence": True, "alcohol_involved": False,
                                      "commercial_use": False, "cause": "mechanical_breakdown"}))
        self.assertEqual((out["status"], out["rule"], out["estimated_payable_inr"]),
                         ("REJECT_RECOMMENDED", "R2", 0))
        self.assertIn("EXCLUSION", out["flags"])

    def test_R3_missing_documents_wins_before_payout_rules(self):
        out = run(claim(documents_submitted=["RC"]))
        self.assertEqual((out["status"], out["rule"]), ("DOCS_PENDING", "R3"))
        self.assertEqual(out["missing_documents"], ["DRIVING_LICENCE", "REPAIR_ESTIMATE", "PHOTOS"])

    def test_R4_high_value_is_strictly_more_than_100000(self):
        over = run(claim(claim_type="glass", documents_submitted=["RC", "PHOTOS", "REPAIR_ESTIMATE"],
                         estimate=[{"item": "Glass", "part_type": "glass",
                                    "amount_inr": 101001}]))
        self.assertEqual(over["status"], "SENIOR_REVIEW")
        self.assertIn("HIGH_VALUE", over["flags"])
        at = run(claim(claim_type="glass", documents_submitted=["RC", "PHOTOS", "REPAIR_ESTIMATE"],
                       estimate=[{"item": "Glass", "part_type": "glass",
                                  "amount_inr": 101000}]))     # payout exactly 100000
        self.assertNotIn("HIGH_VALUE", at["flags"])

    def test_R4_total_loss_is_strictly_more_than_75pct(self):
        out = run(claim(estimate=[{"item": "Panel", "part_type": "plastic",
                                   "amount_inr": 375001}]))
        self.assertIn("TOTAL_LOSS_CANDIDATE", out["flags"])
        self.assertEqual(out["status"], "SENIOR_REVIEW")

    def test_R5_early_claim_manual_review(self):
        out = run(claim(incident_date="2026-01-10"))
        self.assertEqual((out["status"], out["rule"]), ("MANUAL_REVIEW", "R5"))

    def test_R6_is_strictly_less_than_ncb(self):
        p = policy(ncb_percent=20, base_od_premium_inr=10000)   # stake 2000
        below = run(claim(claim_type="glass",
                          documents_submitted=["RC", "PHOTOS", "REPAIR_ESTIMATE"],
                          estimate=[{"item": "Glass", "part_type": "glass",
                                     "amount_inr": 2999}]), p=p)   # payout 1999
        self.assertEqual((below["status"], below["rule"]), ("CUSTOMER_CONFIRMATION_PENDING", "R6"))
        self.assertIn("NCB_ADVISORY", below["flags"])
        equal = run(claim(claim_type="glass",
                          documents_submitted=["RC", "PHOTOS", "REPAIR_ESTIMATE"],
                          estimate=[{"item": "Glass", "part_type": "glass",
                                     "amount_inr": 3000}]), p=p)    # payout 2000
        self.assertEqual((equal["status"], equal["rule"]), ("FAST_TRACK_APPROVED", "R7"))
        self.assertNotIn("NCB_ADVISORY", equal["flags"])

    def test_R6_can_be_skipped_after_customer_continues(self):
        p = policy(ncb_percent=20, base_od_premium_inr=10000)
        c = claim(claim_type="glass", documents_submitted=["RC", "PHOTOS", "REPAIR_ESTIMATE"],
                  estimate=[{"item": "Glass", "part_type": "glass", "amount_inr": 2999}])
        out = run(c, p=p, skip_ncb=True)
        self.assertEqual((out["status"], out["rule"]), ("FAST_TRACK_APPROVED", "R7"))
        self.assertNotIn("NCB_ADVISORY", out["flags"])

    def test_R7_limit_is_inclusive_at_25000(self):
        p = policy()
        docs = ["RC", "PHOTOS", "REPAIR_ESTIMATE"]
        at = run(claim(claim_type="glass", documents_submitted=docs,
                       estimate=[{"item": "Glass", "part_type": "glass",
                                  "amount_inr": 26000}]), p=p)       # payout 25000
        self.assertEqual((at["status"], at["rule"]), ("FAST_TRACK_APPROVED", "R7"))
        over = run(claim(claim_type="glass", documents_submitted=docs,
                         estimate=[{"item": "Glass", "part_type": "glass",
                                    "amount_inr": 26001}]), p=p)     # payout 25001
        self.assertEqual((over["status"], over["rule"]), ("MANUAL_REVIEW", "R8"))

    def test_R7_requires_network_garage(self):
        out = run(p=policy(_garage_network=False))
        self.assertEqual((out["status"], out["rule"]), ("MANUAL_REVIEW", "R8"))

    def test_first_matching_rule_wins(self):
        # Missing document (R3) outranks high value (R4).
        out = run(claim(claim_type="glass", documents_submitted=["RC"],
                        estimate=[{"item": "Glass", "part_type": "glass",
                                   "amount_inr": 200000}]))
        self.assertEqual((out["status"], out["rule"]), ("DOCS_PENDING", "R3"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
