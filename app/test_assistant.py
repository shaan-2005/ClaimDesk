"""Offline tests for the Level 3 filing assistant's tool layer.

These do NOT call the language model — they test the deterministic parts we
control: the five tools, their validation, the confirmation guard, the
customer-safe payload, and the rejection wording guard. Run the backend first
(python start.py), then:  python test_assistant.py
"""
import json
import sys
import urllib.request

sys.path.insert(0, "backend")
import assistant  # noqa: E402

API = "http://127.0.0.1:8000"
passed = 0
failed = 0


def check(name, ok, extra=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {extra}")


def reset():
    urllib.request.urlopen(urllib.request.Request(
        API + "/api/admin/reset", data=b"{}", headers={"Content-Type": "application/json"})).read()


BASE = {
    "policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "claim_type": "glass",
    "incident_date": "2026-12-05", "garage_id": "G-01",
    "description": "Stone cracked the windscreen.", "cause": "glass_damage",
    "driver_had_valid_licence": True, "alcohol_involved": False,
    "commercial_use": False, "documents_submitted": ["RC", "PHOTOS", "REPAIR_ESTIMATE"],
    "estimate": [{"item": "Glass", "part_type": "glass", "amount_inr": 5000}],
    "customer_confirmed": True,
}

print("== 1. Policy verification ==")
r = assistant._execute_tool("get_policy", {"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321"}, {})
check("valid policy + registration verifies", r.get("ok") and r["policy"]["reg_no"] == "KA-03-LM-4321")
check("policy payload has no internal fields", "flags" not in r["policy"] and "rule" not in r["policy"])
r = assistant._execute_tool("get_policy", {"policy_no": "MP-1006", "reg_no": "KA-99-ZZ-9999"}, {})
check("wrong registration is rejected", r.get("ok") is False)
r = assistant._execute_tool("get_policy", {"policy_no": "", "reg_no": ""}, {})
check("missing policy/reg asks for both", r.get("ok") is False)

print("== 2. Garages & documents ==")
r = assistant._execute_tool("list_garages", {}, {})
check("garages list returned", r.get("ok") and len(r["garages"]) >= 1)
check("garages carry network flag & payment wording",
      all(isinstance(g.get("network"), bool) and g.get("payment") for g in r["garages"]))
r = assistant._execute_tool("get_required_documents", {"claim_type": "glass"}, {})
check("glass documents returned with labels",
      r.get("ok") and any(d["code"] == "RC" for d in r["documents"]))
r = assistant._execute_tool("get_required_documents", {"claim_type": "spaceship"}, {})
check("unknown claim type rejected", r.get("ok") is False)

print("== 3. Filing guardrails ==")
reset()
r = assistant._execute_tool("file_claim", dict(BASE, customer_confirmed=False), {"session_id": "t1"})
check("cannot file without explicit confirmation", r.get("ok") is False)
r = assistant._execute_tool("file_claim", {k: v for k, v in BASE.items() if k != "incident_date"},
                            {"session_id": "t1"})
check("missing required value is refused, not guessed", r.get("ok") is False)
r = assistant._execute_tool("file_claim", dict(BASE, cause="because"), {"session_id": "t1"})
check("unknown cause rejected", r.get("ok") is False)
r = assistant._execute_tool("file_claim", dict(BASE, claim_type="space"), {"session_id": "t1"})
check("unknown claim type rejected", r.get("ok") is False)
r = assistant._execute_tool("file_claim", dict(BASE, estimate=[{"item": "", "part_type": "glass",
                            "amount_inr": 3500}]), {"session_id": "t1"})
check("estimate amount without item name rejected", r.get("ok") is False)
r = assistant._execute_tool("file_claim", dict(BASE, estimate=[{"item": "Glass",
                            "part_type": "glass", "amount_inr": -5}]), {"session_id": "t1"})
check("negative estimate amount rejected", r.get("ok") is False)

print("== 4. Filing returns only customer-safe facts ==")
reset()
r = assistant._execute_tool("file_claim", dict(BASE), {"session_id": "t2"})
check("valid claim files", r.get("ok") and r.get("claim_id"))
check("client payload hides rule ids / flags / explanations",
      not any(k in r for k in ("rule", "flags", "explanation", "engine")))
check("file_claim reports a plain status", isinstance(r.get("status"), str) and r["status"])

print("== 5. Claim status ==")
r = assistant._execute_tool("get_claim_status", {"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321"}, {})
check("status lists claims", r.get("ok") and isinstance(r.get("claims"), list))
if r.get("claims"):
    cid = r["claims"][0]["claim_id"]
    r2 = assistant._execute_tool("get_claim_status",
                                 {"policy_no": "MP-1006", "reg_no": "KA-03-LM-4321", "claim_id": cid}, {})
    check("single-claim status returns customer-safe fields",
          r2.get("ok") and r2.get("claim_id") == cid and "status" in r2)

print("== 6. Rejection wording guard ==")
ctx = {"unconfirmed_rejection": True}
reply = assistant._safe_reply("I'm sorry, your claim is rejected.", ctx)
check("unconfirmed rejection is never repeated to the customer",
      "rejected" not in reply.lower() and "review" in reply.lower())
ctx = {"unconfirmed_rejection": False}
check("normal replies pass through", assistant._safe_reply("Please send your RC.", ctx) == "Please send your RC.")

print("== 7. Argument parsing & endpoints ==")
check("dict arguments pass through", assistant._parse_arguments({"a": 1}) == {"a": 1})
check("JSON string arguments parse", assistant._parse_arguments('{"a": 1}') == {"a": 1})
check("bad JSON becomes empty dict", assistant._parse_arguments("{bad") == {})
primary, fallback = assistant._chat_url("https://lpu-hack.ackodev.com/openai")
check("chat URL uses /v1 with a non-/v1 fallback",
      primary.endswith("/openai/v1/chat/completions") and fallback.endswith("/openai/chat/completions"))

reset()
print(f"\n{passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
