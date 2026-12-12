"""ClaimDesk backend API - http://localhost:8000

Python standard library only (same choice as the kit's starter stub).
Serves the contract endpoints from 02-rules Part C that check_practice.py calls,
plus the extra endpoints the customer app (port 3000) and ops app (port 3001) use.
Both apps talk to this one backend and this one SQLite database.

Run:  python backend/server.py
"""
import json
import re
import urllib.parse
from datetime import date
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import assistant
import db
import rules

OPS_APP_ORIGINS = "*"          # the two static apps run on other ports, so allow all


def _labels(codes):
    return [rules.DOC_LABELS.get(c, c) for c in codes]


def _payout_estimate(claim, engine):
    """What the customer is told the claim is worth. An ops-set amount
    (including Rs 0) always wins over the engine's estimate; when nothing
    has been estimated yet we return None so the UI hides the row."""
    approved = claim.get("approved_amount_inr")
    if approved is not None:
        return int(approved)          # Rs 0 is a real answer - show it
    est = engine["estimated_payable_inr"]
    # A real estimate that nets to Rs 0 after the deductible is still a real
    # answer and must be shown. Hide the row only when nothing was estimated.
    return int(est) if (claim.get("estimate") or est) else None


def _enqueue_notification(dbx, claim_id, ts, template, engine):
    """Record a B4 notification in the outbox and the audit trail (once)."""
    recipient = "ops_lead" if template == "SLA_BREACH" else "customer"
    subject = _notification_title(template)
    body = _notification_text(template, engine)
    if db.enqueue_outbox(dbx, claim_id, ts, template, recipient, subject, body):
        visibility = "internal" if recipient == "ops_lead" else "customer"
        db.insert_event(dbx, claim_id, ts, "system", "NOTIFICATION", visibility, subject, body)
        return True
    return False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # --- plumbing -------------------------------------------------------------
    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", OPS_APP_ORIGINS)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw or b"{}")

    def do_OPTIONS(self):  # CORS preflight for the browser apps
        self._send(204, {})

    def log_message(self, fmt, *args):  # keep the console readable
        print(f"[api] {self.command} {self.path}")

    # --- routing --------------------------------------------------------------
    def do_GET(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
            path = parsed.path.rstrip("/") or "/"
            if path == "/api/meta":
                self.route_meta()
            elif path == "/api/assistant/status":
                self._send(200, {"configured": assistant.is_configured(),
                                 "model": assistant.DEFAULT_MODEL})
            elif path == "/api/policy-lookup":
                self.route_policy_lookup(params)
            elif path == "/api/my/claims":
                self.route_my_claims(params)
            elif re.fullmatch(r"/api/my/claims/[^/]+", path):
                self.route_my_claim_detail(path.rsplit("/", 1)[1], params)
            elif path == "/api/claims":
                self.route_claim_list(params)
            elif re.fullmatch(r"/api/claims/[^/]+", path):
                self.route_claim_detail(path.rsplit("/", 1)[1])
            else:
                self._send(404, {"error": "Not found"})
        except Exception as exc:  # noqa: BLE001
            self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_POST(self):
        try:
            path = urllib.parse.urlparse(self.path).path.rstrip("/")
            body = self._body()
            if path == "/api/admin/reset":
                db.reset_db()
                self._send(200, {"ok": True, "reset_to": "seed_claims.json"})
            elif path == "/api/assistant/chat":
                self.route_assistant_chat(body)
            elif path == "/api/claims":
                self.route_file_claim(body)
            elif path == "/api/admin/run-sla":
                self.route_run_sla(body)
            elif re.fullmatch(r"/api/my/claims/[^/]+/documents", path):
                self.route_send_documents(path.split("/")[4], body)
            elif re.fullmatch(r"/api/my/claims/[^/]+/decision", path):
                self.route_claim_decision(path.split("/")[4], body)
            elif re.fullmatch(r"/api/claims/[^/]+/status", path):
                self.route_status_change(path.split("/")[3], body)
            elif re.fullmatch(r"/api/claims/[^/]+/notes", path):
                self.route_add_note(path.split("/")[3], body)
            else:
                self._send(404, {"error": "Not found"})
        except Exception as exc:  # noqa: BLE001
            self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

    # --- meta -----------------------------------------------------------------
    def route_meta(self):
        dbx = db.conn()
        try:
            garages = [dict(r) for r in dbx.execute(
                "SELECT garage_id, name, city, network FROM garages ORDER BY city, name")]
        finally:
            dbx.close()
        for g in garages:
            g["network"] = bool(g["network"])
        self._send(200, {
            "claim_types": [{"value": k, "label": v} for k, v in rules.CLAIM_TYPES.items()],
            "causes": [{"value": k, "label": v} for k, v in rules.CAUSES.items()],
            "part_types": rules.PART_TYPES,
            "doc_requirements": rules.DOC_REQUIREMENTS,
            "doc_labels": rules.DOC_LABELS,
            "statuses": [{"value": s, "label": info["label"]} for s, info in rules.STATUS_INFO.items()],
            "garages": garages,
            "deductible_inr": rules.DEDUCTIBLE_INR,
        })

    # --- customer: policy lookup with registration check ------------------------
    def _lookup_policy(self, params):
        """Shared by all customer endpoints: find the policy and verify the
        vehicle registration matches it. The judges' contract endpoint
        POST /api/claims does NOT require a registration (their claims carry
        none), so the check lives here, in the customer-facing flow."""
        policy_no = (params.get("policy_no") or "").strip().upper()
        reg_no = params.get("reg_no") or ""
        if not policy_no:
            return None, (400, {"error": "Please enter your policy number."})
        dbx = db.conn()
        try:
            policy = db.get_policy(dbx, policy_no)
        finally:
            dbx.close()
        if not policy:
            return None, (404, {"error": "We couldn't find a policy with that number. "
                                         "Check the policy number and try again."})
        if rules.normalize_reg(reg_no) != rules.normalize_reg(policy["reg_no"]):
            return None, (404, {"error": "That registration number doesn't match this policy. "
                                         "Check the vehicle registration and try again."})
        policy = dict(policy)
        policy["zero_dep_addon"] = bool(policy["zero_dep_addon"])
        return policy, None

    def route_policy_lookup(self, params):
        policy, err = self._lookup_policy(params)
        if err:
            self._send(*err)
            return
        policy["zero_dep_addon"] = bool(policy["zero_dep_addon"])
        self._send(200, {"policy": policy})

    def route_my_claims(self, params):
        policy, err = self._lookup_policy(params)
        if err:
            self._send(*err)
            return
        dbx = db.conn()
        try:
            rows = dbx.execute(
                "SELECT * FROM claims WHERE policy_no = ? ORDER BY created_at DESC, claim_id DESC",
                (policy["policy_no"],)).fetchall()
            claims = []
            for row in rows:
                c = db.row_to_claim(row)
                claims.append({
                    "claim_id": c["claim_id"],
                    "claim_type": c["claim_type"],
                    "type_label": rules.CLAIM_TYPES.get(c["claim_type"], c["claim_type"]),
                    "status": c["status"],
                    "status_plain": rules.STATUS_INFO.get(c["status"], {}).get("customer_plain", c["status"]),
                    "incident_date": c["incident_date"],
                    "status_updated_at": c["status_updated_at"],
                    "estimate_total_inr": c["estimate_total_inr"],
                    "estimated_payable_inr": c["estimated_payable_inr"],
                    "approved_amount_inr": c["approved_amount_inr"],
                    "missing_documents": _labels(c["missing_documents"] or []),
                    "waiting_days": _waiting_days(c["status_updated_at"]),
                })
        finally:
            dbx.close()
        self._send(200, {"policy": policy, "claims": claims})

    def _customer_payload(self, dbx, claim_id, policy):
        """The shape every customer endpoint returns for one claim."""
        claim = db.get_claim(dbx, claim_id)
        garage = db.get_garage(dbx, claim.get("garage_id"))
        engine, _, _ = db.run_engine_for_claim(dbx, claim)
        events = db.get_events(dbx, claim_id, visibility="customer")
        claim["status_plain"] = rules.STATUS_INFO.get(claim["status"], {}).get(
            "customer_plain", claim["status"])
        return {
            "claim": claim,
            "policy": policy,
            "garage": garage,
            "status_plain": claim["status_plain"],
            "next_step": rules.customer_next_step(policy, claim, garage, engine),
            "payout_estimate_inr": _payout_estimate(claim, engine),
            "missing_document_labels": _labels(claim["missing_documents"] or []),
            "decision_pending": claim["status"] == "CUSTOMER_CONFIRMATION_PENDING",
            "events": events,
        }

    def route_my_claim_detail(self, claim_id, params):
        policy, err = self._lookup_policy(params)
        if err:
            self._send(*err)
            return
        dbx = db.conn()
        try:
            claim = db.get_claim(dbx, claim_id)
            if not claim or claim["policy_no"] != policy["policy_no"]:
                self._send(404, {"error": "We couldn't find that claim on this policy."})
                return
            payload = self._customer_payload(dbx, claim_id, policy)
        finally:
            dbx.close()
        self._send(200, payload)

    # --- customer: send missing documents from the tracking page -----------------
    def route_send_documents(self, claim_id, body):
        """Customer submits a missing document. The engine re-runs, so once
        nothing is missing the claim leaves DOCS_PENDING (e.g. to fast-track)."""
        dbx = db.conn()
        try:
            policy = db.get_policy(dbx, (body.get("policy_no") or "").strip().upper())
            reg_ok = policy and rules.normalize_reg(body.get("reg_no") or "") \
                == rules.normalize_reg(policy["reg_no"])
            if not policy or not reg_ok:
                self._send(404, {"error": "Policy number and registration do not match."})
                return
            claim = db.get_claim(dbx, claim_id)
            if not claim or claim["policy_no"] != policy["policy_no"]:
                self._send(404, {"error": "We couldn't find that claim on this policy."})
                return
            if claim["status"] != "DOCS_PENDING":
                self._send(400, {"error": "This claim is not waiting for documents right now."})
                return
            missing = set(claim["missing_documents"] or [])
            added = [d for d in dict.fromkeys(body.get("documents") or []) if d in missing]
            if not added:
                self._send(400, {"error": "Tick at least one of the documents we asked for."})
                return

            claim["documents_submitted"] = sorted(set(claim["documents_submitted"]) | set(added))
            engine, _, _ = db.run_engine_for_claim(dbx, claim)
            now = db.now_ist()
            old_status = claim["status"]
            status_changed = engine["status"] != old_status
            # status_updated_at changes ONLY on a real status change.
            if status_changed:
                dbx.execute(
                    "UPDATE claims SET documents_submitted = ?, status = ?, status_updated_at = ?, "
                    "flags = ?, missing_documents = ?, estimated_payable_inr = ?, engine_explanation = ? "
                    "WHERE claim_id = ?",
                    (json.dumps(claim["documents_submitted"]), engine["status"], now,
                     json.dumps(engine["flags"]), json.dumps(engine["missing_documents"]),
                     engine["estimated_payable_inr"], engine["explanation"], claim_id))
            else:
                dbx.execute(
                    "UPDATE claims SET documents_submitted = ?, flags = ?, missing_documents = ?, "
                    "estimated_payable_inr = ?, engine_explanation = ? WHERE claim_id = ?",
                    (json.dumps(claim["documents_submitted"]), json.dumps(engine["flags"]),
                     json.dumps(engine["missing_documents"]), engine["estimated_payable_inr"],
                     engine["explanation"], claim_id))
            labels = ", ".join(rules.DOC_LABELS.get(d, d) for d in added)
            db.insert_event(dbx, claim_id, now, "customer", "DOCUMENTS_RECEIVED", "customer",
                            "Documents received", f"You sent: {labels}.")
            db.insert_event(dbx, claim_id, now, "system", "ENGINE_DECISION", "internal",
                            "Engine re-decision", engine["explanation"])
            if status_changed:
                plain = rules.STATUS_INFO[engine["status"]]["customer_plain"]
                db.insert_event(dbx, claim_id, now, "system", "STATUS_CHANGED", "customer",
                                f"Update: {plain}",
                                _status_customer_detail(engine["status"], engine["estimated_payable_inr"]),
                                old_status=old_status, new_status=engine["status"])
                for template in engine["notifications"]:
                    if template == "ACK":
                        continue          # ACK is only for brand-new claims
                    _enqueue_notification(dbx, claim_id, now, template, engine)
            dbx.commit()
            policy = dict(policy)
            policy["zero_dep_addon"] = bool(policy["zero_dep_addon"])
            payload = self._customer_payload(dbx, claim_id, policy)
        finally:
            dbx.close()
        self._send(200, payload)

    # --- customer: R6 continue / withdraw decision ------------------------------
    def route_claim_decision(self, claim_id, body):
        """PC7: on an NCB advisory the customer chooses to go ahead (normal
        triage continues, R6 skipped) or to withdraw the claim entirely."""
        decision = str(body.get("decision") or "").strip().lower()
        if decision not in ("continue", "withdraw"):
            self._send(400, {"error": "decision must be 'continue' or 'withdraw'"})
            return
        dbx = db.conn()
        try:
            policy = db.get_policy(dbx, (body.get("policy_no") or "").strip().upper())
            reg_ok = policy and rules.normalize_reg(body.get("reg_no") or "") \
                == rules.normalize_reg(policy["reg_no"])
            if not policy or not reg_ok:
                self._send(404, {"error": "Policy number and registration do not match."})
                return
            claim = db.get_claim(dbx, claim_id)
            if not claim or claim["policy_no"] != policy["policy_no"]:
                self._send(404, {"error": "We couldn't find that claim on this policy."})
                return
            if claim["status"] != "CUSTOMER_CONFIRMATION_PENDING":
                self._send(400, {"error": "This claim is not waiting on a decision right now."})
                return
            now = db.now_ist()
            old_status = claim["status"]
            if decision == "withdraw":
                dbx.execute(
                    "UPDATE claims SET status = 'WITHDRAWN', status_updated_at = ?, "
                    "ncb_decision = 'withdraw' WHERE claim_id = ?", (now, claim_id))
                db.insert_event(dbx, claim_id, now, "customer", "DECISION", "customer",
                                "You withdrew this claim",
                                "You decided not to go ahead, so nothing is paid and your "
                                "no-claim bonus is protected.")
                db.enqueue_outbox(dbx, claim_id, now, "WITHDRAWN", "customer",
                                  "Withdrawal confirmed",
                                  "You withdrew this claim. Your no-claim bonus is protected.")
            else:
                claim["ncb_decision"] = "continue"
                engine, _, _ = db.run_engine_for_claim(dbx, claim)
                dbx.execute(
                    "UPDATE claims SET status = ?, status_updated_at = ?, ncb_decision = 'continue', "
                    "flags = ?, missing_documents = ?, estimated_payable_inr = ?, "
                    "engine_explanation = ? WHERE claim_id = ?",
                    (engine["status"], now, json.dumps(engine["flags"]),
                     json.dumps(engine["missing_documents"]), engine["estimated_payable_inr"],
                     engine["explanation"], claim_id))
                db.insert_event(dbx, claim_id, now, "customer", "DECISION", "customer",
                                "You chose to go ahead",
                                "You decided this claim is worth filing, so we carried on.")
                plain = rules.STATUS_INFO[engine["status"]]["customer_plain"]
                db.insert_event(dbx, claim_id, now, "system", "STATUS_CHANGED", "customer",
                                f"Update: {plain}",
                                _status_customer_detail(engine["status"],
                                                        engine["estimated_payable_inr"]),
                                old_status=old_status, new_status=engine["status"])
                for template in engine["notifications"]:
                    if template != "ACK":
                        _enqueue_notification(dbx, claim_id, now, template, engine)
            dbx.commit()
            policy = dict(policy)
            policy["zero_dep_addon"] = bool(policy["zero_dep_addon"])
            payload = self._customer_payload(dbx, claim_id, policy)
        finally:
            dbx.close()
        self._send(200, payload)

    # --- Level 3: filing assistant ---------------------------------------------
    def route_assistant_chat(self, body):
        """Proxy one assistant turn. The browser never sees the API key; the
        agent can only act through the five tools in assistant.py."""
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            self._send(400, {"error": "messages must be a non-empty list"})
            return
        session_id = str(body.get("session_id") or "anonymous")
        try:
            result = assistant.run_chat(messages, session_id=session_id)
        except assistant.NotConfigured as exc:
            self._send(503, {"error": str(exc), "configured": False})
            return
        except assistant.AssistantError as exc:
            self._send(502, {"error": str(exc)})
            return
        self._send(200, result)

    # --- contract endpoint (also used by the customer app) ----------------------
    def route_file_claim(self, body):
        policy_no = (body.get("policy_no") or "").strip().upper()
        if not policy_no:
            self._send(400, {"error": "policy_no is required"})
            return
        # A lost confirmation must never file the same claim twice: the customer
        # app sends the same idempotency_key when it re-submits a draft, and the
        # original claim (with its original response) comes back instead.
        idem_key = str(body.get("idempotency_key") or "").strip()
        dbx = db.conn()
        try:
            if idem_key:
                found = db.get_idempotent(dbx, idem_key)
                if found and db.get_claim(dbx, found[0]):
                    self._send(200, json.loads(found[1]))
                    return
            policy = db.get_policy(dbx, policy_no)
            if not policy:
                self._send(404, {"error": f"Unknown policy_no {policy_no}"})
                return
            # Registration is optional on the API (the judges' claims have none),
            # but when the customer app sends one, it must match the policy.
            if body.get("reg_no") and rules.normalize_reg(body["reg_no"]) != rules.normalize_reg(policy["reg_no"]):
                self._send(400, {"error": "Vehicle registration does not match this policy"})
                return
            claim_type = body.get("claim_type")
            if claim_type not in rules.CLAIM_TYPES:
                self._send(400, {"error": f"claim_type must be one of {sorted(rules.CLAIM_TYPES)}"})
                return
            # Invalid or future incident dates are rejected outright; the form
            # blocks them too, but the API has to hold on its own.
            try:
                incident_when = date.fromisoformat(str(body.get("incident_date") or ""))
            except ValueError:
                self._send(400, {"error": "Please give the date of the incident (YYYY-MM-DD)."})
                return
            if incident_when > rules.parse_ts(db.now_ist()).date():
                self._send(400, {"error": "The incident date can't be in the future. "
                                           "Please check it and try again."})
                return
            # Estimate lines: amounts must be numbers, never negative, and a
            # line with money attached needs an item name (never drop it silently).
            for line in (body.get("estimate") or []):
                if not str(line.get("item", "")).strip():
                    raw_amt = line.get("amount_inr")
                    if raw_amt in (None, ""):
                        continue        # truly empty line
                    try:
                        blank_amt = float(raw_amt)
                    except (TypeError, ValueError):
                        self._send(400, {"error": "Estimate amounts must be numbers."})
                        return
                    if blank_amt != 0:
                        self._send(400, {"error": "Each repair estimate line with an amount "
                                                  "needs a short item name."})
                        return
                    continue
                amt = line.get("amount_inr")
                if amt is None:
                    continue
                try:
                    amt = float(amt)
                except (TypeError, ValueError):
                    self._send(400, {"error": "Estimate amounts must be numbers."})
                    return
                if amt < 0:
                    self._send(400, {"error": "Estimate amounts can't be negative."})
                    return

            claim_id = body.get("claim_id") or db.next_claim_id(dbx)
            if db.get_claim(dbx, claim_id):
                self._send(409, {"error": f"Claim {claim_id} already exists"})
                return

            estimate = [{"item": str(line.get("item", "")).strip(),
                         "part_type": str(line.get("part_type", "")).lower(),
                         "amount_inr": _as_int(line.get("amount_inr"))}
                        for line in (body.get("estimate") or []) if str(line.get("item", "")).strip()]
            claim = {
                "claim_id": claim_id,
                "policy_no": policy_no,
                "claim_type": claim_type,
                "incident_date": body["incident_date"],
                "reported_at": body.get("reported_at") or db.now_ist(),
                "garage_id": body.get("garage_id"),
                "description": str(body.get("description") or "").strip(),
                "declarations": body.get("declarations") or {},
                "documents_submitted": [str(d) for d in (body.get("documents_submitted") or [])],
                "estimate": estimate,
            }
            engine, eng_policy, eng_garage = db.run_engine_for_claim(dbx, claim)
            claim["status"] = engine["status"]      # customer_next_step() reads this
            now = db.now_ist()
            dbx.execute(
                db.CLAIM_INSERT,
                (claim["claim_id"], claim["policy_no"], claim["claim_type"], claim["incident_date"],
                 claim["reported_at"], claim.get("garage_id"), claim["description"],
                 json.dumps(claim["declarations"]), json.dumps(claim["documents_submitted"]),
                 json.dumps(claim["estimate"]), engine["status"], now, 0, None, None,
                 json.dumps(engine["flags"]), json.dumps(engine["missing_documents"]),
                 engine["estimated_payable_inr"], engine["explanation"], now, None))
            db.insert_event(dbx, claim_id, now, "customer", "FILED", "customer",
                            "Claim received", "We got your claim and it's in our system.")
            db.insert_event(dbx, claim_id, now, "system", "ENGINE_DECISION", "internal",
                            "Engine decision", engine["explanation"])
            for template in engine["notifications"]:
                _enqueue_notification(dbx, claim_id, now, template, engine)
            response = {
                "claim_id": claim_id,
                "status": engine["status"],
                "flags": engine["flags"],
                "estimated_payable_inr": engine["estimated_payable_inr"],
                "missing_documents": engine["missing_documents"],
                "notifications": engine["notifications"],
                # extras for the UI (the checker only reads the contract fields above)
                "status_plain": rules.STATUS_INFO[engine["status"]]["customer_plain"],
                "missing_document_labels": _labels(engine["missing_documents"]),
                "explanation": engine["explanation"],
                "rule": engine["rule"],
                "decision_pending": engine["status"] == "CUSTOMER_CONFIRMATION_PENDING",
                "next_step": rules.customer_next_step(eng_policy, claim, eng_garage, engine),
            }
            if idem_key:
                db.store_idempotent(dbx, idem_key, claim_id, response)
            dbx.commit()
            self._send(200, response)
        finally:
            dbx.close()

    # --- contract endpoint ------------------------------------------------------
    def route_run_sla(self, body):
        now = body.get("now") or db.now_ist()
        now_dt = rules.parse_ts(now)
        dbx = db.conn()
        try:
            claims = db.get_all_claims(dbx)
            actions = rules.compute_sla_actions(claims, now_dt)
            out = []
            for item in actions:
                claim, action = item["claim"], item["action"]
                cid = claim["claim_id"]
                # Idempotent per (claim, action, now): running the job twice for
                # the same `now` must not repeat an action.
                if not db.mark_sla_action(dbx, cid, action, now):
                    continue
                if action == "REMINDER_SENT":                                   # S1
                    dbx.execute("UPDATE claims SET reminders_sent = reminders_sent + 1, "
                                "last_reminder_at = ? WHERE claim_id = ?", (now, cid))
                    if db.enqueue_outbox(dbx, cid, now, "REMINDER", "customer", "Reminder sent",
                                         "We reminded you that documents are still pending."):
                        db.insert_event(dbx, cid, now, "system", "NOTIFICATION", "customer",
                                        "Reminder sent",
                                        "We reminded you that documents are still pending.")
                elif action == "AUTO_CLOSED":                                   # S2
                    dbx.execute("UPDATE claims SET status = 'AUTO_CLOSED', status_updated_at = ? "
                                "WHERE claim_id = ?", (now, cid))
                    db.insert_event(dbx, cid, now, "system", "STATUS_CHANGED",
                                    "customer", "Update: Closed automatically",
                                    old_status=claim["status"], new_status="AUTO_CLOSED")
                    if db.enqueue_outbox(dbx, cid, now, "AUTO_CLOSED", "customer",
                                         "Auto-close notice sent",
                                         "Your claim was closed because documents never arrived."):
                        db.insert_event(dbx, cid, now, "system", "NOTIFICATION", "customer",
                                        "Auto-close notice sent",
                                        "Your claim was closed because documents never arrived.")
                elif action == "SLA_BREACH":                                    # S3
                    body = (f"{cid} has been in {claim['status']} for more than 48 hours.")
                    if db.enqueue_outbox(dbx, cid, now, "SLA_BREACH", "ops_lead",
                                         "SLA breach alert (ops lead)", body):
                        db.insert_event(dbx, cid, now, "system", "NOTIFICATION", "internal",
                                        "SLA breach alert (ops lead)", body)
                out.append({"claim_id": cid, "action": action})
            dbx.commit()
        finally:
            dbx.close()
        self._send(200, {"actions": out})

    # --- ops: queue + detail + actions -------------------------------------------
    def route_claim_list(self, params):
        status_filter = params.get("status") or "ALL"
        search = (params.get("q") or "").strip().lower()
        sort = params.get("sort") or "waiting"
        dbx = db.conn()
        try:
            rows = [db.row_to_claim(r) for r in dbx.execute("SELECT * FROM claims")]
            policies = {p["policy_no"]: p for p in (dict(r) for r in dbx.execute("SELECT * FROM policies"))}
            garages = {g["garage_id"]: dict(g) for g in dbx.execute("SELECT * FROM garages")}
        finally:
            dbx.close()
        counts = {}
        for c in rows:
            counts[c["status"]] = counts.get(c["status"], 0) + 1

        claims = []
        for c in rows:
            p = policies.get(c["policy_no"], {})
            g = garages.get(c.get("garage_id"), {})
            row = {
                "claim_id": c["claim_id"],
                "policy_no": c["policy_no"],
                "holder_first_name": p.get("holder_first_name", ""),
                "reg_no": p.get("reg_no", ""),
                "make_model": p.get("make_model", ""),
                "claim_type": c["claim_type"],
                "type_label": rules.CLAIM_TYPES.get(c["claim_type"], c["claim_type"]),
                "status": c["status"],
                "status_label": rules.STATUS_INFO.get(c["status"], {}).get("label", c["status"]),
                "status_plain": rules.STATUS_INFO.get(c["status"], {}).get("customer_plain", c["status"]),
                "incident_date": c["incident_date"],
                "status_updated_at": c["status_updated_at"],
                "created_at": c.get("created_at"),
                "waiting_seconds": _waiting_seconds(c["status_updated_at"]),
                "closed": c["status"] in rules.CLOSED_STATUSES,
                "estimate_total_inr": c["estimate_total_inr"],
                "estimated_payable_inr": c["estimated_payable_inr"],
                "approved_amount_inr": c["approved_amount_inr"],
                "missing_documents": c["missing_documents"] or [],
                "garage_name": g.get("name", ""),
                "flags": c["flags"] or [],
            }
            claims.append(row)

        if status_filter != "ALL":
            claims = [c for c in claims if c["status"] == status_filter]
        if search:
            claims = [c for c in claims if search in " ".join(
                str(c.get(k, "")) for k in ("claim_id", "policy_no", "holder_first_name",
                                            "reg_no", "make_model")).lower()]
        if sort == "newest":
            claims.sort(key=lambda c: (c.get("created_at") or "", c["claim_id"]), reverse=True)
        else:  # waiting longest first; closed claims sink to the bottom
            claims.sort(key=lambda c: (c["closed"], c["waiting_seconds"] * -1))
        self._send(200, {"claims": claims, "status_counts": counts})

    def route_claim_detail(self, claim_id):
        dbx = db.conn()
        try:
            claim = db.get_claim(dbx, claim_id)
            if not claim:
                self._send(404, {"error": f"No claim {claim_id}"})
                return
            policy = db.get_policy(dbx, claim["policy_no"])
            garage = db.get_garage(dbx, claim.get("garage_id"))
            engine, _, _ = db.run_engine_for_claim(dbx, claim)
            events = db.get_events(dbx, claim_id)
            outbox = db.get_outbox(dbx, claim_id)
        finally:
            dbx.close()
        policy["zero_dep_addon"] = bool(policy["zero_dep_addon"])
        self._send(200, {
            "claim": claim,
            "policy": policy,
            "garage": garage,
            "engine": {
                "rule": engine["rule"],
                "reason": engine["reason"],
                "predicted_status": engine["status"],
                "explanation": engine["explanation"],
                "estimated_payable_inr": engine["estimated_payable_inr"],
                "gross_estimate_inr": engine["gross_estimate_inr"],
                "ncb_stake_inr": engine["ncb_stake_inr"],
                "missing_documents": engine["missing_documents"],
                "car_age_months": engine["car_age_months"],
                "approved_claims_this_year": engine["approved_claims_this_year"],
                "breakdown": engine["breakdown"],
                "flags": [{"code": f, "reason": rules.FLAG_REASONS.get(f, "")}
                          for f in (claim.get("flags") or [])],
            },
            "outbox": outbox,
            "can_confirm_rejection": claim["status"] == "REJECT_RECOMMENDED",
            "ncb_decision": claim.get("ncb_decision"),
            "events": events,
            "now": db.now_ist(),
        })

    def route_status_change(self, claim_id, body):
        new_status = body.get("status")
        if new_status not in rules.OPS_STATUSES:
            self._send(400, {"error": f"status must be one of {rules.OPS_STATUSES}"})
            return
        note = str(body.get("note") or "").strip()
        has_amount = "approved_amount_inr" in body and body.get("approved_amount_inr") is not None
        new_amount = None
        if has_amount:
            # Rs 0 is a valid approved amount; negatives and non-numbers are not.
            try:
                new_amount = rules.round_half_up(Fraction(str(body["approved_amount_inr"])))
            except (TypeError, ValueError, ArithmeticError):
                self._send(400, {"error": "approved_amount_inr must be a number"})
                return
            if new_amount < 0:
                self._send(400, {"error": "The approved amount can't be negative."})
                return
        dbx = db.conn()
        try:
            claim = db.get_claim(dbx, claim_id)
            if not claim:
                self._send(404, {"error": f"No claim {claim_id}"})
                return
            old_status = claim["status"]
            if new_status == old_status and not note and not has_amount:
                self._send(400, {"error": f"Claim is already {new_status}; add a note or an amount instead."})
                return
            now = db.now_ist()
            amount = claim.get("approved_amount_inr")
            if has_amount:
                amount = new_amount
            status_changed = new_status != old_status
            if status_changed:
                # status_updated_at moves ONLY when the status actually changes.
                dbx.execute(
                    "UPDATE claims SET status = ?, status_updated_at = ?, approved_amount_inr = ? "
                    "WHERE claim_id = ?", (new_status, now, amount, claim_id))
            else:
                dbx.execute("UPDATE claims SET approved_amount_inr = ? WHERE claim_id = ?",
                            (amount, claim_id))
            if status_changed:
                plain = rules.STATUS_INFO[new_status]["customer_plain"]
                detail = _status_customer_detail(new_status, amount)
                db.insert_event(dbx, claim_id, now, "ops", "STATUS_CHANGED", "customer",
                                f"Update: {plain}", detail, old_status=old_status,
                                new_status=new_status)
            elif has_amount and amount != claim.get("approved_amount_inr"):
                db.insert_event(dbx, claim_id, now, "ops", "AMOUNT_UPDATED", "internal",
                                "Approved amount updated", f"New amount: Rs {int(amount):,}.")
            if note:
                db.insert_event(dbx, claim_id, now, "ops", "NOTE_ADDED", "internal",
                                "Internal note added", note)
            dbx.commit()
        finally:
            dbx.close()
        self._send(200, {"ok": True, "claim_id": claim_id, "status": new_status})

    def route_add_note(self, claim_id, body):
        note = str(body.get("note") or "").strip()
        if not note:
            self._send(400, {"error": "Note cannot be empty"})
            return
        dbx = db.conn()
        try:
            if not db.get_claim(dbx, claim_id):
                self._send(404, {"error": f"No claim {claim_id}"})
                return
            db.insert_event(dbx, claim_id, db.now_ist(), "ops", "NOTE_ADDED", "internal",
                            "Internal note added", note)
            dbx.commit()
        finally:
            dbx.close()
        self._send(200, {"ok": True})


# --- small helpers --------------------------------------------------------------

def _as_int(value):
    try:
        return rules.round_half_up(Fraction(str(value)))
    except (TypeError, ValueError, ArithmeticError):
        return 0


def _waiting_seconds(ts):
    import datetime as _dt
    if not ts:
        return 0
    updated = rules.parse_ts(ts)
    now = _dt.datetime.now()
    return max(0, int((now - updated).total_seconds()))


def _waiting_days(ts):
    return _waiting_seconds(ts) // 86400


def _notification_title(template):
    return {
        "ACK": "Confirmation sent",
        "DOCS_MISSING": "We asked you for documents",
        "APPROVED": "Approval message sent",
        "NCB_ADVISORY": "No-claim bonus advisory sent",
        "REMINDER": "Reminder sent",
        "AUTO_CLOSED": "Auto-close notice sent",
        "WITHDRAWN": "Withdrawal confirmed",
    }.get(template, template)


def _notification_text(template, engine):
    if template == "DOCS_MISSING":
        return "We messaged you: please send " + ", ".join(
            _labels(engine.get("missing_documents") or [])) + "."
    if template == "APPROVED":
        return f"We messaged you: approved for Rs {engine.get('estimated_payable_inr', 0):,}."
    if template == "NCB_ADVISORY":
        return (f"We messaged you: payout Rs {engine.get('estimated_payable_inr', 0):,} vs no-claim "
                f"bonus at stake Rs {engine.get('ncb_stake_inr', 0):,}. Your call.")
    if template == "REMINDER":
        return "We reminded you that documents are still pending."
    if template == "AUTO_CLOSED":
        return "Your claim was closed because documents never arrived."
    return "We sent you a confirmation message."


def _status_customer_detail(new_status, amount):
    if new_status in ("FAST_TRACK_APPROVED", "APPROVED") and amount is not None:
        return f"Good news: your claim is approved for Rs {int(amount):,}."
    if new_status == "SETTLED" and amount is not None:
        return f"Your claim is settled. Rs {int(amount):,} has been paid."
    return ""


def make_httpd(port=8000):
    return ThreadingHTTPServer(("0.0.0.0", port), Handler)


if __name__ == "__main__":
    db.init_db()
    print("ClaimDesk backend on http://0.0.0.0:8000  (database:", db.DB_PATH, ")")
    make_httpd(8000).serve_forever()
