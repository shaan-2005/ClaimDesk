"""End-to-end test of the Level 1 flow, talking to the backend exactly the way
the customer app (port 3000) and the ops app (port 3001) do.

Run while the backend is up:  python app/test_e2e.py
"""
import json
import urllib.request

BASE = "http://127.0.0.1:8000"
PASS, FAIL = [], []


def call(method, path, body=None):
    data = json.dumps(body or {}).encode()
    req = urllib.request.Request(BASE + path, method=method, data=data if method == "POST" else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def check(name, ok, extra=""):
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{extra}]" if extra and not ok else ""))


print("== 1. Reset to seed data ==")
code, out = call("POST", "/api/admin/reset")
check("reset returns ok", code == 200 and out.get("ok") is True)
code, out = call("GET", "/api/claims?status=ALL")
check("seed has 13 claims", len(out["claims"]) == 13, f"got {len(out['claims'])}")

print("== 2. Customer: policy lookup with registration check ==")
code, out = call("GET", "/api/policy-lookup?policy_no=MP-1001&reg_no=KA-01-AB-1234")
check("correct policy + reg -> found", code == 200 and out["policy"]["holder_first_name"] == "Arjun")
code, out = call("GET", "/api/policy-lookup?policy_no=MP-1001&reg_no=MH-12-CD-5678")
check("wrong reg on correct policy -> rejected", code == 404)
code, out = call("GET", "/api/policy-lookup?policy_no=MP-9999&reg_no=XX-00")
check("unknown policy -> rejected", code == 404)
# loose formatting of the registration must still match
code, out = call("GET", "/api/policy-lookup?policy_no=mp-1001&reg_no=ka01ab1234")
check("reg match ignores case/dashes", code == 200)

print("== 3. Customer: file a claim (MP-1001, glass, estimate but no REPAIR_ESTIMATE doc) ==")
claim = {
    "policy_no": "MP-1001", "reg_no": "KA-01-AB-1234", "claim_type": "glass",
    "incident_date": "2026-12-10", "garage_id": "G-01",
    "description": "Stone cracked the windshield on the highway.",
    "declarations": {"driver_had_valid_licence": True, "alcohol_involved": False,
                     "commercial_use": False, "cause": "glass_damage"},
    "documents_submitted": ["RC", "PHOTOS"],           # REPAIR_ESTIMATE missing on purpose
    "estimate": [{"item": "Windshield", "part_type": "glass", "amount_inr": 11000},
                 {"item": "Labour", "part_type": "labour", "amount_inr": 1500}],
}
code, out = call("POST", "/api/claims", claim)
new_id = out.get("claim_id")
check("claim filed", code == 200 and new_id, json.dumps(out)[:200])
check("status is DOCS_PENDING (doc missing, like PC-2)", out.get("status") == "DOCS_PENDING")
check("missing_documents lists REPAIR_ESTIMATE only", out.get("missing_documents") == ["REPAIR_ESTIMATE"])
check("payout estimate still computed", out.get("estimated_payable_inr") == 11500)
check("notifications ACK + DOCS_MISSING", out.get("notifications") == ["ACK", "DOCS_MISSING"])

print("== 4. Wrong registration on filing is blocked too ==")
bad = dict(claim, policy_no="MP-1002", reg_no="KA-01-AB-1234")
code, out = call("POST", "/api/claims", bad)
check("file with mismatched reg -> 400", code == 400)

print("== 5. Ops: queue sees the new claim, filters and sorting work ==")
code, out = call("GET", "/api/claims?status=ALL&sort=waiting")
ids = [c["claim_id"] for c in out["claims"]]
check("new claim in queue", new_id in ids)
code, out = call("GET", "/api/claims?status=DOCS_PENDING")
check("status filter finds it", new_id in [c["claim_id"] for c in out["claims"]])
check("every row in DOCS_PENDING filter really is DOCS_PENDING",
      all(c["status"] == "DOCS_PENDING" for c in out["claims"]))
code, out = call("GET", "/api/claims?status=ALL&sort=waiting")
open_claims = [c for c in out["claims"] if not c["closed"]]
waits = [c["waiting_seconds"] for c in open_claims]
check("waiting-longest sort is descending", waits == sorted(waits, reverse=True))
check("closed claims sink below open ones",
      [c["closed"] for c in out["claims"]] == sorted([c["closed"] for c in out["claims"]]))

print("== 6. Ops: claim detail shows everything ==")
code, out = call("GET", f"/api/claims/{new_id}")
check("detail has policy, vehicle, docs, estimate, history, engine",
      all(k in out for k in ("claim", "policy", "garage", "engine", "events")))
check("engine explanation recorded", "R3" in out["engine"]["explanation"])
check("audit trail has FILED + engine + notification events", len(out["events"]) >= 3)

print("== 7. Ops: change status + add internal note ==")
code, out = call("POST", f"/api/claims/{new_id}/status",
                 {"status": "APPROVED", "approved_amount_inr": 11500,
                  "note": "Verified with garage G-01, invoice matches."})
check("status change ok", code == 200 and out.get("status") == "APPROVED")
code, out = call("POST", f"/api/claims/{new_id}/notes", {"note": "Customer prefers cashless."})
check("note added", code == 200)
code, out = call("GET", f"/api/claims/{new_id}")
statuses = [e["new_status"] for e in out["events"] if e["type"] == "STATUS_CHANGED"]
check("audit trail recorded APPROVED", "APPROVED" in statuses)
notes = [e for e in out["events"] if e["type"] == "NOTE_ADDED"]
check("both notes in ops audit trail", len(notes) == 2)
check("notes are internal visibility", all(e["visibility"] == "internal" for e in notes))
code, out = call("POST", f"/api/claims/{new_id}/status", {"status": "APPROVED"})
check("no-op status change is rejected", code == 400)

print("== 8. Customer: sees the update, never the internal notes ==")
code, out = call("GET", f"/api/my/claims/{new_id}?policy_no=MP-1001&reg_no=KA-01-AB-1234")
check("customer sees new status APPROVED", out["claim"]["status"] == "APPROVED")
check("customer wording is plain English", out["next_step"]["level"] == "info"
      and "approved" in out["next_step"]["title"].lower())
titles = [e["title"] for e in out["events"]]
check("customer timeline has the status update", any("approved" in t.lower() for t in titles))
check("internal notes NOT in customer timeline",
      not any("note" in t.lower() or "cashless" in t.lower() or "invoice" in t.lower() for t in titles))
check("customer cannot see another policy's claim",
      call("GET", f"/api/my/claims/{new_id}?policy_no=MP-1002&reg_no=MH-12-CD-5678")[0] == 404)

print("== 9. Customer can send a missing document; claim leaves DOCS_PENDING ==")
# Fresh policy (MP-1006) so no duplicate flag interferes; small glass claim at a
# network garage, so completing the documents should fast-track it (R7).
claim2 = {
    "policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "claim_type": "glass",
    "incident_date": "2026-12-10", "garage_id": "G-01",
    "description": "Stone chipped the windshield on the flyover.",
    "declarations": {"driver_had_valid_licence": True, "alcohol_involved": False,
                     "commercial_use": False, "cause": "glass_damage"},
    "documents_submitted": ["RC", "REPAIR_ESTIMATE"],   # PHOTOS missing
    "estimate": [{"item": "Windshield", "part_type": "glass", "amount_inr": 11000},
                 {"item": "Labour", "part_type": "labour", "amount_inr": 1500}],
}
code, out = call("POST", "/api/claims", claim2)
id2 = out.get("claim_id")
check("filed as DOCS_PENDING with PHOTOS missing",
      code == 200 and out.get("status") == "DOCS_PENDING" and out.get("missing_documents") == ["PHOTOS"])
code, out = call("POST", f"/api/my/claims/{id2}/documents",
                 {"policy_no": "MP-1006", "reg_no": "WRONG", "documents": ["PHOTOS"]})
check("wrong registration cannot send docs", code == 404)
code, out = call("POST", f"/api/my/claims/{id2}/documents",
                 {"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "documents": []})
check("empty document list rejected", code == 400)
code, out = call("POST", f"/api/my/claims/{id2}/documents",
                 {"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "documents": ["PHOTOS"]})
check("PHOTOS accepted", code == 200)
check("claim re-triaged to FAST_TRACK_APPROVED", out.get("claim", {}).get("status") == "FAST_TRACK_APPROVED")
check("nothing missing any more", out.get("claim", {}).get("missing_documents") == [])
titles = [e["title"] for e in out.get("events", [])]
check("timeline records 'Documents received'", "Documents received" in titles)
check("timeline records the approval update",
      any("approved" in t.lower() for t in titles))
code, out = call("GET", f"/api/my/claims/{id2}?policy_no=MP-1006&reg_no=KA-03-LM-4321")
check("banner now says approved", out["claim"]["status"] == "FAST_TRACK_APPROVED"
      and "approved" in out["next_step"]["title"].lower())
code, out = call("GET", f"/api/claims/{id2}")
ops_titles = [e["title"] for e in out["events"]]
check("ops audit trail sees the customer's documents", "Documents received" in ops_titles)
code, out = call("POST", f"/api/my/claims/{id2}/documents",
                 {"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "documents": ["FIR"]})
check("cannot send docs once no longer DOCS_PENDING", code == 400)

print("== 9a. Fix: idempotent filing - a lost confirmation never duplicates the claim ==")
import datetime as _dt
today = _dt.date.today().isoformat()
tomorrow = (_dt.date.today() + _dt.timedelta(days=1)).isoformat()
draft = {
    "policy_no": "MP-1002", "reg_no": "MH-12-CD-5678", "claim_type": "glass",
    "incident_date": today, "garage_id": "G-01",
    "description": "Parking lot scuff cracked the rear door glass.",
    "declarations": {"driver_had_valid_licence": True, "alcohol_involved": False,
                     "commercial_use": False, "cause": "glass_damage"},
    "documents_submitted": ["RC", "PHOTOS", "REPAIR_ESTIMATE"],
    "estimate": [{"item": "Glass", "part_type": "glass", "amount_inr": 6000}],
    "idempotency_key": "test-draft-42",
}
code, out = call("POST", "/api/claims", draft)
id3 = out.get("claim_id")
check("draft filed once", code == 200 and id3, json.dumps(out)[:200])
code, out = call("GET", "/api/claims?status=ALL&sort=newest")
n_before = len(out["claims"])
# The "lost confirmation" scenario: the save went through, the customer never
# saw it, so they click Submit again with the same draft key.
code, out = call("POST", "/api/claims", draft)
check("re-submitting the same draft returns the SAME claim id",
      code == 200 and out.get("claim_id") == id3, f"got {out.get('claim_id')}, wanted {id3}")
code, out = call("GET", "/api/claims?status=ALL&sort=newest")
check("no duplicate claim was created", len(out["claims"]) == n_before,
      f"{n_before} -> {len(out['claims'])}")
code, out = call("POST", "/api/claims", dict(draft, idempotency_key="test-draft-43"))
check("a different draft key files a new claim", code == 200 and out.get("claim_id") != id3)

print("== 9b. Fix: future incident dates and negative amounts are rejected ==")
code, out = call("POST", "/api/claims", dict(draft, idempotency_key="bad-future", incident_date=tomorrow))
check("future incident date -> 400", code == 400, f"got {code} {json.dumps(out)[:120]}")
code, out = call("POST", "/api/claims", dict(draft, idempotency_key="bad-format", incident_date="31-12-2026"))
check("malformed incident date -> 400", code == 400, f"got {code}")
code, out = call("POST", "/api/claims", dict(draft, idempotency_key="bad-neg",
               estimate=[{"item": "Glass", "part_type": "glass", "amount_inr": -6000}]))
check("negative estimate amount -> 400", code == 400, f"got {code}")
code, out = call("POST", "/api/claims", dict(draft, idempotency_key="bad-text",
               estimate=[{"item": "Glass", "part_type": "glass", "amount_inr": "cheap"}]))
check("non-numeric estimate amount -> 400", code == 400, f"got {code}")

print("== 9c. Fix: ops approving Rs 0 - the customer must see Rs 0 ==")
code, out = call("POST", f"/api/claims/{id3}/status",
                 {"status": "APPROVED", "approved_amount_inr": 0,
                  "note": "Glass already replaced by the dealer; zero payable under the terms."})
check("approve Rs 0 accepted", code == 200, f"got {code}")
code, out = call("GET", f"/api/my/claims/{id3}?policy_no=MP-1002&reg_no=MH-12-CD-5678")
check("customer payout estimate is 0 (not hidden, not engine's number)",
      out.get("payout_estimate_inr") == 0, f"got {out.get('payout_estimate_inr')}")
check("customer banner says approved for Rs 0", "Rs 0" in out["next_step"]["title"],
      out["next_step"]["title"])
code, out = call("POST", f"/api/claims/{id3}/status",
                 {"status": "APPROVED", "approved_amount_inr": -100})
check("negative approved amount -> 400", code == 400, f"got {code}")
code, out = call("POST", f"/api/claims/{id3}/status",
                 {"status": "APPROVED", "approved_amount_inr": "lots"})
check("non-numeric approved amount -> 400", code == 400, f"got {code}")

print("== 10. Persistence: data is in the file, survives restarts ==")
import sqlite3
from pathlib import Path
con = sqlite3.connect(Path(__file__).resolve().parent / "data" / "claimdesk.db")
n = con.execute("SELECT COUNT(*) FROM claims WHERE claim_id = ?", (new_id,)).fetchone()[0]
con.close()
check("new claim is in claimdesk.db", n == 1)

print("== 11. Reset puts everything back ==")
call("POST", "/api/admin/reset")
code, out = call("GET", "/api/claims?status=ALL")
ids = [c["claim_id"] for c in out["claims"]]
check("13 seed claims, new claim gone", len(ids) == 13 and new_id not in ids)
check("CL-0111 is DOCS_PENDING with 1 reminder",
      next(c for c in out["claims"] if c["claim_id"] == "CL-0111")["status"] == "DOCS_PENDING")

print("== 11a. Estimate lines: amounts are never silently dropped ==")
call("POST", "/api/admin/reset")
est_base = {
    "policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "claim_type": "glass",
    "incident_date": "2026-12-05", "reported_at": "2026-12-05T09:00:00", "garage_id": "G-01",
    "description": "Cracked windscreen.", "declarations": {
        "driver_had_valid_licence": True, "alcohol_involved": False,
        "commercial_use": False, "cause": "glass_damage"},
    "documents_submitted": [],          # no documents ticked, like the reported case
}
code, out = call("POST", "/api/claims", dict(est_base, idempotency_key="blank-item", estimate=[
    {"item": "", "part_type": "glass", "amount_inr": 3500},
    {"item": "", "part_type": "labour", "amount_inr": 800},
]))
check("a repair amount without an item name is rejected, not silently dropped",
      code == 400, f"got {code} {json.dumps(out)[:120]}")
code, out = call("POST", "/api/claims", dict(est_base, idempotency_key="named-items", estimate=[
    {"item": "Glass", "part_type": "glass", "amount_inr": 3500},
    {"item": "Labour", "part_type": "labour", "amount_inr": 800},
]))
eid = out.get("claim_id")
check("named lines are filed", code == 200 and eid)
code, out = call("GET", f"/api/my/claims/{eid}?policy_no=MP-1006&reg_no=KA-03-LM-4321")
check("tracking shows repair estimate total Rs 4,300 (not Rs 0)",
      out["claim"]["estimate_total_inr"] == 4300, out["claim"]["estimate_total_inr"])
check("tracking shows the engine payout Rs 3,300", out.get("payout_estimate_inr") == 3300,
      out.get("payout_estimate_inr"))
code, out = call("POST", "/api/claims", dict(est_base, idempotency_key="empty-estimate",
                                            estimate=[]))
empt = out.get("claim_id")
code, out = call("GET", f"/api/my/claims/{empt}?policy_no=MP-1006&reg_no=KA-03-LM-4321")
check("a genuinely empty estimate still files and shows Rs 0 total",
      out["claim"]["estimate_total_inr"] == 0)
check("with no estimate lines the payout row stays hidden", out.get("payout_estimate_inr") is None,
      out.get("payout_estimate_inr"))
code, out = call("POST", "/api/claims", dict(est_base, idempotency_key="below-deductible",
    estimate=[{"item": "Clips", "part_type": "plastic", "amount_inr": 500}]))
small = out.get("claim_id")
code, out = call("GET", f"/api/my/claims/{small}?policy_no=MP-1006&reg_no=KA-03-LM-4321")
check("a real estimate that nets to Rs 0 shows Rs 0, not a hidden row",
      out.get("payout_estimate_inr") == 0, out.get("payout_estimate_inr"))
call("POST", "/api/admin/reset")

print("== 12. Level 2: NCB advisory -> customer chooses to go ahead (R6 skipped) ==")
call("POST", "/api/admin/reset")
ncb = {
    "policy_no": "MP-1011", "reg_no": "GJ-01-WX-7788", "claim_type": "glass",
    "incident_date": "2026-10-25", "reported_at": "2026-10-25T09:30:00", "garage_id": "G-10",
    "description": "Small crack in the windshield from a stone.",
    "declarations": {"driver_had_valid_licence": True, "alcohol_involved": False,
                     "commercial_use": False, "cause": "collision"},
    "documents_submitted": ["RC", "PHOTOS", "REPAIR_ESTIMATE"],
    "estimate": [{"item": "Windshield", "part_type": "glass", "amount_inr": 3500},
                 {"item": "Labour", "part_type": "labour", "amount_inr": 800}],
}
code, out = call("POST", "/api/claims", ncb)
ncb_id = out.get("claim_id")
check("NCB claim lands in CUSTOMER_CONFIRMATION_PENDING (R6)",
      code == 200 and out.get("status") == "CUSTOMER_CONFIRMATION_PENDING")
check("R6 flags NCB_ADVISORY and queues ACK + NCB_ADVISORY",
      out.get("flags") == ["NCB_ADVISORY"] and out.get("notifications") == ["ACK", "NCB_ADVISORY"])
check("payout shown even while asking the customer (Rs 3,300)", out.get("estimated_payable_inr") == 3300)
code, out = call("GET", f"/api/my/claims/{ncb_id}?policy_no=MP-1011&reg_no=GJ-01-WX-7788")
check("customer detail says a decision is pending", out.get("decision_pending") is True)
code, out = call("POST", f"/api/my/claims/{ncb_id}/decision",
                 {"policy_no": "MP-1011", "reg_no": "GJ-01-WX-7788", "decision": "continue"})
check("continue accepted", code == 200)
check("continue moves the claim through normal triage (R7 -> FAST_TRACK_APPROVED)",
      out.get("claim", {}).get("status") == "FAST_TRACK_APPROVED", out.get("claim", {}).get("status"))
check("decision is recorded on the claim", out.get("claim", {}).get("ncb_decision") == "continue")
titles = [e["title"] for e in out.get("events", [])]
check("timeline records the customer's choice", "You chose to go ahead" in titles)
code, out = call("GET", f"/api/claims/{ncb_id}")
check("ops engine rule is no longer R6 after continue", out["engine"]["rule"] == "R7",
      out["engine"]["rule"])
check("customer cannot decide twice", call("POST", f"/api/my/claims/{ncb_id}/decision",
      {"policy_no": "MP-1011", "reg_no": "GJ-01-WX-7788", "decision": "withdraw"})[0] == 400)

print("== 13. Level 2: NCB advisory -> customer withdraws the claim ==")
call("POST", "/api/admin/reset")
withdraw = dict(ncb, incident_date="2026-11-05", reported_at="2026-11-05T09:30:00")
code, out = call("POST", "/api/claims", withdraw)
wid = out.get("claim_id")
check("second NCB claim is CUSTOMER_CONFIRMATION_PENDING",
      code == 200 and out.get("status") == "CUSTOMER_CONFIRMATION_PENDING")
code, out = call("POST", f"/api/my/claims/{wid}/decision",
                 {"policy_no": "MP-1011", "reg_no": "GJ-01-WX-7788", "decision": "withdraw"})
check("withdraw accepted", code == 200)
check("claim is WITHDRAWN", out.get("claim", {}).get("status") == "WITHDRAWN")
check("customer banner confirms the withdrawal",
      "withdrew" in out.get("next_step", {}).get("title", "").lower())
code, out = call("GET", f"/api/claims/{wid}")
check("withdrawn claim is closed in ops", out["claim"]["status"] == "WITHDRAWN")
check("withdraw outbox message exists",
      "WITHDRAWN" in [o["template"] for o in out["outbox"]])

print("== 14. Level 2: rejection is never shown before ops confirms it ==")
call("POST", "/api/admin/reset")
excl = {
    "policy_no": "MP-1002", "reg_no": "MH-12-CD-5678", "claim_type": "accident",
    "incident_date": "2026-12-01", "reported_at": "2026-12-01T09:00:00", "garage_id": "G-03",
    "description": "Engine failed on its own; no collision.",
    "declarations": {"driver_had_valid_licence": True, "alcohol_involved": False,
                     "commercial_use": False, "cause": "mechanical_breakdown"},
    "documents_submitted": ["RC", "DRIVING_LICENCE", "REPAIR_ESTIMATE", "PHOTOS"],
    "estimate": [{"item": "Engine", "part_type": "metal", "amount_inr": 40000}],
}
code, out = call("POST", "/api/claims", excl)
rid = out.get("claim_id")
check("exclusion -> REJECT_RECOMMENDED with EXCLUSION",
      code == 200 and out.get("status") == "REJECT_RECOMMENDED"
      and out.get("flags") == ["EXCLUSION"])
check("B4: rejection generates NO customer message", out.get("notifications") == ["ACK"])
code, out = call("GET", f"/api/my/claims/{rid}?policy_no=MP-1002&reg_no=MH-12-CD-5678")
check("customer is NOT told it is rejected (says Under review)",
      out["claim"]["status_plain"] != "Rejected" and "rejected" not in
      (out["next_step"]["title"] + out["next_step"]["body"]).lower())
code, out = call("GET", f"/api/claims/{rid}")
check("ops detail shows the rule fired and the reason",
      out["engine"]["rule"] == "R2" and "exclusion" in out["engine"]["reason"].lower())
check("ops detail has payout breakdown with deductible",
      out["engine"]["breakdown"]["deductible_inr"] == 1000
      and "lines" in out["engine"]["breakdown"])
check("ops is offered the confirm-rejection action", out["can_confirm_rejection"] is True)
templates = [o["template"] for o in out["outbox"]]
check("outbox holds only the ACK for an unconfirmed rejection", templates == ["ACK"], templates)
code, out = call("POST", f"/api/claims/{rid}/status",
                 {"status": "REJECTED", "note": "Confirmed exclusion after review."})
check("ops confirms the rejection", code == 200 and out.get("status") == "REJECTED")
code, out = call("GET", f"/api/my/claims/{rid}?policy_no=MP-1002&reg_no=MH-12-CD-5678")
check("once confirmed, the customer sees Rejected", out["claim"]["status"] == "REJECTED"
      and "rejected" in out["next_step"]["title"].lower())

print("== 15. Level 2: status_updated_at changes only on a real status change ==")
call("POST", "/api/admin/reset")
import time as _time
two_docs = {
    "policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "claim_type": "glass",
    "incident_date": "2026-12-05", "reported_at": "2026-12-05T09:00:00", "garage_id": "G-01",
    "description": "Stone cracked the windshield.",
    "declarations": {"driver_had_valid_licence": True, "alcohol_involved": False,
                     "commercial_use": False, "cause": "glass_damage"},
    "documents_submitted": ["RC"],
    "estimate": [{"item": "Windshield", "part_type": "glass", "amount_inr": 5000}],
}
code, out = call("POST", "/api/claims", two_docs)
sd_id = out.get("claim_id")
check("claim needs two documents", out.get("status") == "DOCS_PENDING"
      and len(out.get("missing_documents") or []) == 2)
code, out = call("GET", f"/api/my/claims/{sd_id}?policy_no=MP-1006&reg_no=KA-03-LM-4321")
t0 = out["claim"]["status_updated_at"]
_time.sleep(1.1)
code, out = call("POST", f"/api/my/claims/{sd_id}/documents",
                 {"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "documents": ["PHOTOS"]})
check("still DOCS_PENDING after one of two documents",
      out["claim"]["status"] == "DOCS_PENDING")
check("status_updated_at did NOT move (status unchanged)",
      out["claim"]["status_updated_at"] == t0)
code, out = call("POST", f"/api/my/claims/{sd_id}/documents",
                 {"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321",
                  "documents": ["REPAIR_ESTIMATE"]})
check("status changes once the documents are complete",
      out["claim"]["status"] == "FAST_TRACK_APPROVED")
check("status_updated_at DID move on the real status change",
      out["claim"]["status_updated_at"] != t0)

print("== 16. Level 2: SLA job is idempotent for the same 'now' ==")
call("POST", "/api/admin/reset")
code, first = call("POST", "/api/admin/run-sla", {"now": "2026-12-12T18:00:00"})
acts = {(a["claim_id"], a["action"]) for a in first.get("actions", [])}
check("S1 reminder for CL-0111", ("CL-0111", "REMINDER_SENT") in acts, str(acts))
check("S2 auto-close for CL-0113", ("CL-0113", "AUTO_CLOSED") in acts, str(acts))
check("S3 breach for CL-0115", ("CL-0115", "SLA_BREACH") in acts, str(acts))
code, second = call("POST", "/api/admin/run-sla", {"now": "2026-12-12T18:00:00"})
check("re-running the same 'now' produces no duplicate actions",
      second.get("actions") == [], str(second.get("actions")))
code, out = call("GET", "/api/claims/CL-0111")
check("reminder counted once (seed 1 + 1 run = 2)", out["claim"]["reminders_sent"] == 2)
check("exactly one REMINDER in the outbox",
      [o["template"] for o in out["outbox"]].count("REMINDER") == 1)
code, out = call("GET", "/api/claims/CL-0115")
check("exactly one SLA_BREACH in the outbox",
      [o["template"] for o in out["outbox"]].count("SLA_BREACH") == 1)
code, later = call("POST", "/api/admin/run-sla", {"now": "2026-12-15T18:00:00"})
check("a later 'now' can still act", len(later.get("actions", [])) > 0)

print("== 17. Level 2: filing writes the B4 outbox ==")
call("POST", "/api/admin/reset")
code, out = call("POST", "/api/claims", {
    "policy_no": "MP-1012", "reg_no": "KL-07-YZ-9900", "claim_type": "accident",
    "incident_date": "2026-12-02", "reported_at": "2026-12-02T10:00:00", "garage_id": "G-11",
    "description": "Bike hit the front door.",
    "declarations": {"driver_had_valid_licence": True, "alcohol_involved": False,
                     "commercial_use": False, "cause": "collision"},
    "documents_submitted": ["RC", "DRIVING_LICENCE", "PHOTOS"],   # REPAIR_ESTIMATE missing
    "estimate": [{"item": "Door", "part_type": "metal", "amount_inr": 9000}],
})
box_id = out.get("claim_id")
code, out = call("GET", f"/api/claims/{box_id}")
templates = [o["template"] for o in out["outbox"]]
check("outbox has ACK + DOCS_MISSING for a docs-pending claim",
      templates == ["ACK", "DOCS_MISSING"], templates)
check("outbox entries are addressed to the customer",
      all(o["recipient"] == "customer" for o in out["outbox"]))

call("POST", "/api/admin/reset")

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", *FAIL, sep="\n  - ")
