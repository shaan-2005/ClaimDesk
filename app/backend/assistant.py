"""Level 3: the customer-app chat assistant.

The assistant is a tool-calling agent. The model never touches SQLite: every
fact or action goes through one of the five tools below, and those tools call
the existing ClaimDesk HTTP API. The API key is read from the environment and
never reaches the browser.

Env vars:
  CLAIMDESK_LLM_API_KEY       required (aliases: OPENAI_API_KEY, LLM_API_KEY)
  CLAIMDESK_LLM_BASE_URL      default https://lpu-hack.ackodev.com/openai
  CLAIMDESK_LLM_MODEL         default vultr/glm-5.3
  CLAIMDESK_API_URL           default http://127.0.0.1:8000
  CLAIMDESK_ASSISTANT_MAX_TOOL_CALLS  default 6
"""
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

import db
import rules

DEFAULT_BASE_URL = "https://lpu-hack.ackodev.com/openai"
DEFAULT_MODEL = "vultr/glm-5.3"
KEY_ENV_NAMES = ("CLAIMDESK_LLM_API_KEY", "OPENAI_API_KEY", "LLM_API_KEY")


class AssistantError(Exception):
    """The assistant could not complete the turn."""


class NotConfigured(AssistantError):
    """No API key is available."""


def _max_tool_calls():
    try:
        return max(1, min(12, int(os.environ.get("CLAIMDESK_ASSISTANT_MAX_TOOL_CALLS", "6"))))
    except (TypeError, ValueError):
        return 6


def _api_base():
    return os.environ.get("CLAIMDESK_API_URL", "http://127.0.0.1:8000").rstrip("/")


def _api_key():
    for name in KEY_ENV_NAMES:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def is_configured():
    return bool(_api_key())


def _api(method, path, body=None, timeout=20):
    """Call one of ClaimDesk's own public API endpoints."""
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(_api_base() + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {}
        return {"ok": False, "error": payload.get("error") or f"API returned {exc.code}"}
    except Exception as exc:                                  # network/self-call failure
        return {"ok": False, "error": f"Could not reach the claim service ({exc.__class__.__name__})."}
    try:
        payload = json.loads(raw)
    except ValueError:
        return {"ok": False, "error": "The claim service returned an unexpected response."}
    if isinstance(payload, dict):
        payload.setdefault("ok", True)
    return payload


# --- tool implementations -----------------------------------------------------

def _tool_get_policy(args):
    policy_no = str(args.get("policy_no") or "").strip()
    reg_no = str(args.get("reg_no") or "").strip()
    if not policy_no or not reg_no:
        return {"ok": False, "error": "Ask the customer for both the policy number and the vehicle registration."}
    query = urllib.parse.urlencode({"policy_no": policy_no, "reg_no": reg_no})
    out = _api("GET", "/api/policy-lookup?" + query)
    if not out.get("ok"):
        return {"ok": False, "error": out.get("error") or "Policy not found."}
    p = out.get("policy") or {}
    return {
        "ok": True,
        "policy": {
            "policy_no": p.get("policy_no"),
            "holder_first_name": p.get("holder_first_name"),
            "make_model": p.get("make_model"),
            "reg_no": p.get("reg_no"),
            "start_date": p.get("start_date"),
            "end_date": p.get("end_date"),
            "zero_dep_addon": bool(p.get("zero_dep_addon")),
        },
    }


def _tool_list_garages(_args):
    out = _api("GET", "/api/meta")
    if not out.get("ok"):
        return {"ok": False, "error": out.get("error") or "Garage list unavailable."}
    garages = [{
        "garage_id": g.get("garage_id"),
        "name": g.get("name"),
        "city": g.get("city"),
        "network": bool(g.get("network")),
        "payment": "cashless possible" if g.get("network") else "customer pays, then reimbursement",
    } for g in (out.get("garages") or [])]
    return {"ok": True, "garages": garages}


def _tool_get_required_documents(args):
    claim_type = str(args.get("claim_type") or "").strip().lower()
    out = _api("GET", "/api/meta")
    if not out.get("ok"):
        return {"ok": False, "error": out.get("error") or "Document rules unavailable."}
    requirements = out.get("doc_requirements") or {}
    if claim_type not in requirements:
        return {"ok": False, "error": "claim_type must be one of: " + ", ".join(sorted(requirements)),
                "claim_types": sorted(requirements)}
    labels = out.get("doc_labels") or {}
    return {
        "ok": True,
        "claim_type": claim_type,
        "documents": [{"code": d, "label": labels.get(d, d)} for d in requirements[claim_type]],
    }


def _claim_payload_for_assistant(res):
    """Only customer-safe fields: no rule ids, flags, internal notes or a
    rejection that ops has not confirmed."""
    return {
        "ok": True,
        "claim_id": res.get("claim_id"),
        "status": res.get("status_plain") or "Under review",
        "estimated_payable_inr": res.get("estimated_payable_inr"),
        "missing_documents": res.get("missing_document_labels") or [],
        "next_step": res.get("next_step"),
        "decision_needed": bool(res.get("decision_pending")),
    }


def _tool_file_claim(args, ctx):
    if args.get("customer_confirmed") is not True:
        return {"ok": False, "error": "Do not file yet: show the summary and wait for an explicit yes, "
                                      "then call file_claim with customer_confirmed=true."}

    required = ("policy_no", "reg_no", "claim_type", "incident_date", "garage_id",
                "description", "cause", "driver_had_valid_licence",
                "alcohol_involved", "commercial_use")
    missing = [name for name in required if args.get(name) in (None, "")]
    if missing:
        return {"ok": False, "error": "Missing values: " + ", ".join(missing) +
                                      ". Ask the customer; never guess these."}
    if not isinstance(args.get("driver_had_valid_licence"), bool) \
            or not isinstance(args.get("alcohol_involved"), bool) \
            or not isinstance(args.get("commercial_use"), bool):
        return {"ok": False, "error": "The licence, alcohol and commercial-use answers must be true or false."}
    if args.get("cause") not in rules.CAUSES:
        return {"ok": False, "error": "Unknown cause. Ask the customer to pick one of: " + ", ".join(rules.CAUSES)}
    if args.get("claim_type") not in rules.CLAIM_TYPES:
        return {"ok": False, "error": "Unknown claim type. Ask the customer to pick one of: " +
                                      ", ".join(rules.CLAIM_TYPES)}
    if not isinstance(args.get("estimate"), list):
        return {"ok": False, "error": "estimate must be a list (possibly empty)."}

    estimate = []
    for line in args["estimate"]:
        if not isinstance(line, dict):
            return {"ok": False, "error": "Each estimate line must be an object."}
        item = str(line.get("item") or "").strip()
        part_type = str(line.get("part_type") or "").strip().lower()
        amount = line.get("amount_inr")
        if not item:
            return {"ok": False, "error": "Every estimate line needs an item name; ask the customer."}
        if part_type not in rules.PART_TYPES:
            return {"ok": False, "error": "Unknown part type. Ask the customer; valid types: " +
                                          ", ".join(rules.PART_TYPES)}
        try:
            amount = int(round(float(amount)))
        except (TypeError, ValueError):
            return {"ok": False, "error": "Each estimate amount must be a number; ask the customer."}
        if amount < 0:
            return {"ok": False, "error": "Estimate amounts cannot be negative; ask the customer."}
        estimate.append({"item": item, "part_type": part_type, "amount_inr": amount})

    docs = args.get("documents_submitted") or []
    if not isinstance(docs, list):
        return {"ok": False, "error": "documents_submitted must be a list."}
    docs = [str(d).strip().upper() for d in docs if str(d).strip()]

    payload = {
        "policy_no": str(args["policy_no"]).strip(),
        "reg_no": str(args["reg_no"]).strip(),
        "claim_type": args["claim_type"],
        "incident_date": args["incident_date"],
        "garage_id": args["garage_id"],
        "description": str(args["description"]).strip(),
        "declarations": {
            "driver_had_valid_licence": args["driver_had_valid_licence"],
            "alcohol_involved": args["alcohol_involved"],
            "commercial_use": args["commercial_use"],
            "cause": args["cause"],
        },
        "documents_submitted": docs,
        "estimate": estimate,
    }
    # A stable per-session key makes a retried or repeated identical filing
    # return the same claim instead of creating a duplicate.
    digest = hashlib.sha256(json.dumps(
        {"session": ctx.get("session_id"), "payload": payload}, sort_keys=True).encode("utf-8")
    ).hexdigest()[:24]
    payload["idempotency_key"] = "assistant-" + digest

    out = _api("POST", "/api/claims", payload, timeout=30)
    if not out.get("ok"):
        return {"ok": False, "error": out.get("error") or "The claim could not be filed."}
    ctx["unconfirmed_rejection"] = out.get("status") == "REJECT_RECOMMENDED"
    ctx["handoff"] = out.get("status") in ("MANUAL_REVIEW", "SENIOR_REVIEW", "REJECT_RECOMMENDED")
    return _claim_payload_for_assistant(out)


def _tool_get_claim_status(args, ctx):
    policy_no = str(args.get("policy_no") or "").strip()
    reg_no = str(args.get("reg_no") or "").strip()
    claim_id = str(args.get("claim_id") or "").strip()
    if not policy_no or not reg_no:
        return {"ok": False, "error": "Ask the customer for both the policy number and the vehicle registration."}
    query = urllib.parse.urlencode({"policy_no": policy_no, "reg_no": reg_no})
    if not claim_id:
        out = _api("GET", "/api/my/claims?" + query)
        if not out.get("ok"):
            return {"ok": False, "error": out.get("error") or "Claims not found."}
        rows = []
        for c in out.get("claims") or []:
            rows.append({
                "claim_id": c.get("claim_id"),
                "claim_type": c.get("type_label"),
                "status": c.get("status_plain"),
                "incident_date": c.get("incident_date"),
                "missing_documents": c.get("missing_documents") or [],
                "waiting_days": c.get("waiting_days"),
            })
        return {"ok": True, "claims": rows}

    out = _api("GET", f"/api/my/claims/{urllib.parse.quote(claim_id)}?" + query)
    if not out.get("ok"):
        return {"ok": False, "error": out.get("error") or "Claim not found."}
    claim = out.get("claim") or {}
    ctx["unconfirmed_rejection"] = claim.get("status") == "REJECT_RECOMMENDED"
    ctx["handoff"] = claim.get("status") in ("MANUAL_REVIEW", "SENIOR_REVIEW", "REJECT_RECOMMENDED")
    events = [{"title": e.get("title"), "detail": e.get("detail"), "ts": e.get("ts")}
              for e in (out.get("events") or [])[-5:]]
    return {
        "ok": True,
        "claim_id": claim.get("claim_id"),
        "status": claim.get("status_plain"),
        "claim_type": rules.CLAIM_TYPES.get(claim.get("claim_type"), claim.get("claim_type")),
        "incident_date": claim.get("incident_date"),
        "estimated_payable_inr": out.get("payout_estimate_inr"),
        "missing_documents": out.get("missing_document_labels") or [],
        "next_step": out.get("next_step"),
        "decision_needed": bool(out.get("decision_pending")),
        "recent_updates": events,
    }


def _execute_tool(name, args, ctx):
    try:
        if name == "get_policy":
            return _tool_get_policy(args)
        if name == "list_garages":
            return _tool_list_garages(args)
        if name == "get_required_documents":
            return _tool_get_required_documents(args)
        if name == "file_claim":
            return _tool_file_claim(args, ctx)
        if name == "get_claim_status":
            return _tool_get_claim_status(args, ctx)
        return {"ok": False, "error": f"Unknown tool: {name}"}
    except Exception as exc:                                   # never crash the turn
        return {"ok": False, "error": f"{name} failed ({exc.__class__.__name__})."}


# --- tool definitions sent to the model ---------------------------------------

TOOL_DEFINITIONS = [
    {"type": "function", "function": {
        "name": "get_policy",
        "description": "Verify a policy number and vehicle registration. Returns the policy and car details.",
        "parameters": {"type": "object", "properties": {
            "policy_no": {"type": "string", "description": "Policy number, e.g. MP-1001"},
            "reg_no": {"type": "string", "description": "Vehicle registration, e.g. KA-01-AB-1234"},
        }, "required": ["policy_no", "reg_no"], "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "list_garages",
        "description": "List garages the customer can choose, with whether each is in the cashless network.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "get_required_documents",
        "description": "List the documents required for a claim type, with friendly labels.",
        "parameters": {"type": "object", "properties": {
            "claim_type": {"type": "string", "enum": ["accident", "theft", "flood", "glass"]},
        }, "required": ["claim_type"], "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "file_claim",
        "description": ("File the claim. Call ONLY after showing the complete summary and the customer "
                        "says yes. Never guess any field."),
        "parameters": {"type": "object", "properties": {
            "policy_no": {"type": "string"},
            "reg_no": {"type": "string"},
            "claim_type": {"type": "string", "enum": ["accident", "theft", "flood", "glass"]},
            "incident_date": {"type": "string", "description": "YYYY-MM-DD, supplied by the customer"},
            "garage_id": {"type": "string"},
            "description": {"type": "string"},
            "cause": {"type": "string", "enum": ["collision", "theft", "fire", "flood", "glass_damage",
                                                  "mechanical_breakdown", "wear_and_tear", "other"]},
            "driver_had_valid_licence": {"type": "boolean"},
            "alcohol_involved": {"type": "boolean"},
            "commercial_use": {"type": "boolean"},
            "documents_submitted": {"type": "array", "items": {"type": "string",
                "enum": ["RC", "DRIVING_LICENCE", "REPAIR_ESTIMATE", "PHOTOS", "FIR", "BOTH_KEYS"]}},
            "estimate": {"type": "array", "items": {"type": "object", "properties": {
                "item": {"type": "string"},
                "part_type": {"type": "string", "enum": ["metal", "plastic", "rubber", "fibreglass",
                                                          "glass", "paint", "labour", "total"]},
                "amount_inr": {"type": "integer", "minimum": 0},
            }, "required": ["item", "part_type", "amount_inr"], "additionalProperties": False}},
            "customer_confirmed": {"type": "boolean",
                "description": "Must be true only after the customer explicitly approves the summary."},
        }, "required": ["policy_no", "reg_no", "claim_type", "incident_date", "garage_id",
                        "description", "cause", "driver_had_valid_licence", "alcohol_involved",
                        "commercial_use", "documents_submitted", "estimate", "customer_confirmed"],
            "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "get_claim_status",
        "description": ("Get the customer's claims, or one claim's customer-safe status, what is "
                        "missing, the API's payout figure and recent updates."),
        "parameters": {"type": "object", "properties": {
            "policy_no": {"type": "string"},
            "reg_no": {"type": "string"},
            "claim_id": {"type": "string", "description": "Optional; omit to list all claims"},
        }, "required": ["policy_no", "reg_no"], "additionalProperties": False},
    }},
]


# --- model call ---------------------------------------------------------------

def _chat_url(base):
    base = base.rstrip("/")
    if base.endswith("/v1"):
        return base + "/chat/completions", base + "/chat/completions"
    return base + "/v1/chat/completions", base + "/chat/completions"


def _post_json(url, payload, key, timeout):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _chat_completion(messages, key):
    base = os.environ.get("CLAIMDESK_LLM_BASE_URL", DEFAULT_BASE_URL)
    model = os.environ.get("CLAIMDESK_LLM_MODEL", DEFAULT_MODEL)
    try:
        timeout = float(os.environ.get("CLAIMDESK_LLM_TIMEOUT", "60"))
    except ValueError:
        timeout = 60.0
    payload = {
        "model": model,
        "messages": messages,
        "tools": TOOL_DEFINITIONS,
        "tool_choice": "auto",
        "temperature": 0.15,
    }
    primary, fallback = _chat_url(base)
    try:
        data = _post_json(primary, payload, key, timeout)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        # Base URLs differ between providers: /openai/v1/... vs /openai/...
        if exc.code == 404 and fallback != primary:
            try:
                data = _post_json(fallback, payload, key, timeout)
            except urllib.error.HTTPError as exc2:
                detail2 = exc2.read().decode("utf-8", "replace")[:400]
                raise AssistantError(f"LLM returned {exc2.code}: {detail2}") from exc2
        else:
            raise AssistantError(f"LLM returned {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise AssistantError(f"Could not reach the LLM: {exc.reason}") from exc
    except ValueError as exc:
        raise AssistantError("The LLM returned invalid JSON.") from exc

    try:
        choice = (data.get("choices") or [])[0]
        message = choice.get("message") or {}
    except (IndexError, AttributeError) as exc:
        raise AssistantError("The LLM returned no choices.") from exc
    return message


# --- agent loop ---------------------------------------------------------------

def _system_prompt():
    today = db.now_ist()[:10]
    return f"""You are ClaimDesk's filing assistant inside a car-insurance customer app.
Today is {today} (IST).

HARD RULES
1. Use the provided tools for every fact and every action. Never invent or guess policy data,
   garage details, required documents, statuses, amounts or outcomes. Never write to a database.
2. Start by verifying the customer's policy_no and reg_no with get_policy. Do not move on until
   it succeeds. If it fails, ask them to check the two values.
3. Ask ONE question at a time. Never ask for something the customer already told you.
4. Never guess any of: claim type, incident date, cause, driver licence validity, alcohol,
   commercial use, garage, documents held, estimate item or amount. Ask, and wait.
5. Before filing, show a short summary of: policy/car, claim type, incident date, garage,
   cause, licence/alcohol/commercial answers, documents, and estimate lines. Then ask
   "Shall I file this?" and wait for an explicit yes.
6. Call file_claim ONLY after that explicit yes, with customer_confirmed=true and the exact
   values the customer gave. If they change anything, show a new summary and ask again.
7. Never calculate, estimate, approve, reject or predict money. You cannot compute a payout for
   an unfiled claim. If you mention money, quote only a number returned by a tool.
8. Never mention internal rule ids, flags, internal notes or an unconfirmed rejection. A claim
   shown as "Under review" means the claims team is reviewing it - do not call it rejected.
9. If you are unsure, or the claim needs manual/senior review, say the claims/ops team will
   review it and avoid speculation.
10. Keep replies short, friendly and in plain words. Tool calls are visible to the customer,
    so make them purposeful.

Reference values (still ask the customer - do not assume):
- claim types: accident, theft, flood, glass
- causes: collision, theft, fire, flood, glass_damage, mechanical_breakdown, wear_and_tear, other
- document codes: RC, DRIVING_LICENCE, REPAIR_ESTIMATE, PHOTOS, FIR, BOTH_KEYS
"""


def _parse_arguments(raw):
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def _safe_reply(reply, ctx):
    text = (reply or "").strip()
    if ctx.get("unconfirmed_rejection") and re.search(r"\b(reject|rejected|rejection|denied|declined)\b",
                                                      text, re.I):
        return ("Your claim is still with our claims team for review. I can't confirm an outcome yet - "
                "the team will update your tracking page as soon as there is a decision.")
    if not text:
        return ("I'm sorry - I couldn't put that into words. Please try again, or use the claim form / "
                "contact the ops team.")
    return text


def run_chat(messages, session_id="anonymous"):
    """Run one assistant turn. Returns {reply, tool_log, tool_calls}."""
    key = _api_key()
    if not key:
        raise NotConfigured("Set CLAIMDESK_LLM_API_KEY (or OPENAI_API_KEY) and restart the app.")

    convo = [{"role": "system", "content": _system_prompt()}]
    for msg in (messages or [])[-20:]:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = str(msg.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            convo.append({"role": role, "content": content[:4000]})
    if not any(m.get("role") == "user" for m in convo):
        raise AssistantError("The conversation needs a customer message.")

    ctx = {"session_id": str(session_id or "anonymous")[:80],
           "unconfirmed_rejection": False, "handoff": False}
    log = []
    limit = _max_tool_calls()
    used = 0

    for _round in range(limit + 2):
        message = _chat_completion(convo, key)
        content = (message.get("content") or "").strip()
        tool_calls = message.get("tool_calls") or []

        if not tool_calls:
            return {"reply": _safe_reply(content, ctx), "tool_log": log, "tool_calls": used}

        if used + len(tool_calls) > limit:
            return {
                "reply": ("I need a moment to check a few more details. Please try that again, or use the "
                          "claim form - the ops team can also help."),
                "tool_log": log,
                "tool_calls": used,
                "stopped": "tool_limit",
            }

        convo.append({"role": "assistant", "content": content or None, "tool_calls": tool_calls})
        for call in tool_calls:
            fn = (call or {}).get("function") or {}
            name = fn.get("name") or ""
            args = _parse_arguments(fn.get("arguments"))
            result = _execute_tool(name, args, ctx)
            used += 1
            log.append({
                "name": name,
                "arguments": args,
                "ok": bool(result.get("ok")),
                "result": result,
            })
            convo.append({
                "role": "tool",
                "tool_call_id": call.get("id") or f"call-{used}",
                "content": json.dumps(result, ensure_ascii=False),
            })

    return {
        "reply": ("I need a moment to check a few more details. Please try that again, or use the claim "
                  "form - the ops team can also help."),
        "tool_log": log,
        "tool_calls": used,
        "stopped": "tool_limit",
    }
