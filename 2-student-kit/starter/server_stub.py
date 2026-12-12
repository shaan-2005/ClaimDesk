"""OPTIONAL starter: the three API-contract endpoints, wired up and returning placeholders.

You can use ANY stack (Node, Python, Go, Next.js, FastAPI...). This file only shows
the shape of the contract so check_practice.py has something to talk to.
It uses only the Python standard library. Run:  python3 starter/server_stub.py
Then:  python3 check_practice.py http://localhost:8000   (everything will FAIL; that's your job)

Things it deliberately does NOT do: persistence, a UI, the rules engine, the SLA job.
"""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
STATE = {"claims": {}}


def reset():
    seed = json.load(open(DATA / "seed_claims.json"))["claims"]
    STATE["claims"] = {c["claim_id"]: c for c in seed}  # TODO: a real database (SQLite is fine)


def file_claim(c):
    STATE["claims"][c["claim_id"]] = c
    # TODO Level 2: implement 02-rules.md (Parts A, B, C).
    return {"claim_id": c.get("claim_id"), "status": "TODO", "flags": [], "estimated_payable_inr": 0, "missing_documents": [], "notifications": ["ACK"]}


def run_sla(now):
    # TODO Level 2: reminders, auto-close and SLA breach alerts as of `now`.
    return {"actions": []}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/admin/reset":
            reset(); out = {"ok": True}
        elif self.path == "/api/claims":
            out = file_claim(body)
        elif self.path == "/api/admin/run-sla":
            out = run_sla(body.get("now"))
        else:
            self.send_response(404); self.end_headers(); return
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    reset()
    print("Stub listening on http://0.0.0.0:8000")
    HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
