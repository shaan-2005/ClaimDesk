"""SQLite persistence for ClaimDesk.

Single database file at app/data/claimdesk.db, shared by the backend API.
- First run: creates the schema and seeds it from 2-student-kit/data/*.json.
- Restart: keeps whatever is in the file (persistence).
- POST /api/admin/reset: drops and re-seeds, back to exactly the seed data.

JSON-shaped columns (declarations, documents_submitted, estimate, flags,
missing_documents) are stored as TEXT and parsed on the way out.
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import rules

APP_DIR = Path(__file__).resolve().parent.parent          # app/
DATA_DIR = APP_DIR / "data"
DB_PATH = DATA_DIR / "claimdesk.db"
KIT_DATA = APP_DIR.parent / "2-student-kit" / "data"      # kit stays untouched, read-only

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist():
    """Current time in IST, naive string, no timezone suffix (contract rule)."""
    return datetime.now(IST).replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")


def conn():
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=15000")
    return c


SCHEMA = """
CREATE TABLE IF NOT EXISTS policies (
    policy_no TEXT PRIMARY KEY, holder_first_name TEXT, city TEXT,
    make_model TEXT, reg_no TEXT, first_registration_date TEXT,
    idv_inr INTEGER, start_date TEXT, end_date TEXT,
    zero_dep_addon INTEGER, ncb_percent INTEGER, base_od_premium_inr INTEGER
);
CREATE TABLE IF NOT EXISTS garages (
    garage_id TEXT PRIMARY KEY, name TEXT, city TEXT, network INTEGER
);
CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY, policy_no TEXT, claim_type TEXT,
    incident_date TEXT, reported_at TEXT, garage_id TEXT, description TEXT,
    declarations TEXT, documents_submitted TEXT, estimate TEXT,
    status TEXT, status_updated_at TEXT,
    reminders_sent INTEGER DEFAULT 0, last_reminder_at TEXT,
    approved_amount_inr INTEGER,
    flags TEXT, missing_documents TEXT, estimated_payable_inr INTEGER DEFAULT 0,
    engine_explanation TEXT, created_at TEXT, ncb_decision TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id TEXT, ts TEXT, actor TEXT, type TEXT, visibility TEXT,
    title TEXT, detail TEXT, old_status TEXT, new_status TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id TEXT NOT NULL, ts TEXT NOT NULL, template TEXT NOT NULL,
    recipient TEXT NOT NULL, subject TEXT, body TEXT, status TEXT DEFAULT 'PENDING',
    dedupe_key TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS sla_runs (
    claim_id TEXT NOT NULL, action TEXT NOT NULL, now_ts TEXT NOT NULL,
    PRIMARY KEY (claim_id, action, now_ts)
);
CREATE TABLE IF NOT EXISTS claim_idempotency (
    idempotency_key TEXT PRIMARY KEY, claim_id TEXT NOT NULL,
    response_json TEXT NOT NULL, created_at TEXT NOT NULL
);
"""

CLAIM_COLUMNS = (
    "claim_id", "policy_no", "claim_type", "incident_date", "reported_at", "garage_id",
    "description", "declarations", "documents_submitted", "estimate", "status",
    "status_updated_at", "reminders_sent", "last_reminder_at", "approved_amount_inr",
    "flags", "missing_documents", "estimated_payable_inr", "engine_explanation",
    "created_at", "ncb_decision",
)
CLAIM_INSERT = (f"INSERT INTO claims ({', '.join(CLAIM_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in CLAIM_COLUMNS)})")


def ensure_schema(db):
    """Create missing tables and add columns introduced after first release."""
    db.executescript(SCHEMA)
    cols = {r["name"] for r in db.execute("PRAGMA table_info(claims)")}
    if "ncb_decision" not in cols:          # added for the R6 continue/withdraw flow
        db.execute("ALTER TABLE claims ADD COLUMN ncb_decision TEXT")
    db.commit()


def _load_kit(name):
    with open(KIT_DATA / name, encoding="utf-8") as f:
        return json.load(f)


def insert_event(db, claim_id, ts, actor, etype, visibility, title, detail="",
                 old_status="", new_status=""):
    db.execute(
        "INSERT INTO events (claim_id, ts, actor, type, visibility, title, detail, old_status, new_status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (claim_id, ts, actor, etype, visibility, title, detail or "", old_status or "", new_status or ""),
    )


def _seed_outbox(db, claim_id, ts, status, engine):
    """Deterministic outbox for the seed claims, so ops has messages to show."""
    templates = ["ACK"]
    if status == "DOCS_PENDING":
        templates.append("DOCS_MISSING")
    elif status == "FAST_TRACK_APPROVED":
        templates.append("APPROVED")
    elif status == "CUSTOMER_CONFIRMATION_PENDING":
        templates.append("NCB_ADVISORY")
    for template in templates:
        if template == "ACK":
            subject, body = "Confirmation sent", "We got your claim and it is in our system."
        elif template == "DOCS_MISSING":
            subject = "We asked you for documents"
            body = "We messaged you: please send " + ", ".join(
                rules.DOC_LABELS.get(d, d) for d in engine["missing_documents"]) + "."
        elif template == "APPROVED":
            subject = "Approval message sent"
            body = f"We messaged you: approved for Rs {engine['estimated_payable_inr']:,}."
        else:
            subject = "No-claim bonus advisory sent"
            body = (f"We messaged you: payout Rs {engine['estimated_payable_inr']:,} vs no-claim "
                    f"bonus at stake Rs {engine['ncb_stake_inr']:,}. Your call.")
        enqueue_outbox(db, claim_id, ts, template, "customer", subject, body)


def _seed():
    """Fill the database from the kit's JSON files (source of truth).
    Creates the schema first, so it works on a fresh file and after a reset."""
    policies = _load_kit("policies.json")
    garages = _load_kit("garages.json")
    seed_claims = _load_kit("seed_claims.json")["claims"]

    db = conn()
    try:
        ensure_schema(db)
        for p in policies["policies"]:
            v = p["vehicle"]
            db.execute(
                "INSERT INTO policies VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (p["policy_no"], p["holder_first_name"], p["city"], v["make_model"], v["reg_no"],
                 v["first_registration_date"], p["idv_inr"], p["start_date"], p["end_date"],
                 int(p["zero_dep_addon"]), p["ncb_percent"], p["base_od_premium_inr"]),
            )
        for g in garages["garages"]:
            db.execute("INSERT INTO garages VALUES (?,?,?,?)",
                       (g["garage_id"], g["name"], g["city"], int(g["network"])))

        all_claims = [_claim_dict_from_seed(c) for c in seed_claims]
        for raw, cdict in zip(seed_claims, all_claims):
            policy = get_policy(db, cdict["policy_no"])
            garage = get_garage(db, cdict.get("garage_id"))
            engine = rules.evaluate_claim(with_network(policy, garage), cdict, all_claims)
            created = cdict.get("reported_at") or rules.parse_ts(
                cdict.get("status_updated_at")) or "2026-01-01T00:00:00"
            created = created if isinstance(created, str) else created.isoformat(sep="T", timespec="seconds")
            db.execute(CLAIM_INSERT,
                       (cdict["claim_id"], cdict["policy_no"], cdict["claim_type"], cdict["incident_date"],
                        cdict.get("reported_at"), cdict.get("garage_id"), cdict.get("description", ""),
                        json.dumps(cdict.get("declarations") or {}),
                        json.dumps(cdict.get("documents_submitted") or []),
                        json.dumps(cdict.get("estimate") or []),
                        cdict["status"], raw.get("status_updated_at"),
                        int(raw.get("reminders_sent") or 0), raw.get("last_reminder_at"),
                        raw.get("approved_amount_inr"),
                        json.dumps(engine["flags"]), json.dumps(engine["missing_documents"]),
                        engine["estimated_payable_inr"], engine["explanation"], created, None))
            # Give every seeded claim a history so the timeline is never empty
            insert_event(db, cdict["claim_id"], created, "customer", "FILED", "customer",
                         "Claim received", "We got your claim and it's in our system.")
            if cdict.get("status_updated_at") and cdict["status"] != "SUBMITTED":
                insert_event(db, cdict["claim_id"], cdict["status_updated_at"], "system",
                             "STATUS_CHANGED", "customer", "Update: "
                             + rules.STATUS_INFO[cdict["status"]]["customer_plain"],
                             old_status="SUBMITTED", new_status=cdict["status"])
            for i in range(int(cdict.get("reminders_sent") or 0)):
                ts = cdict.get("last_reminder_at") or cdict.get("status_updated_at")
                insert_event(db, cdict["claim_id"], ts, "system", "NOTIFICATION", "customer",
                             "Reminder sent", "We reminded you that documents are still pending.")
            insert_event(db, cdict["claim_id"], created, "system", "ENGINE_DECISION", "internal",
                         "Engine decision", engine["explanation"])
            _seed_outbox(db, cdict["claim_id"], created, cdict["status"], engine)
        db.commit()
    finally:
        db.close()


def _claim_dict_from_seed(raw):
    return {
        "claim_id": raw["claim_id"], "policy_no": raw["policy_no"],
        "claim_type": raw["claim_type"], "incident_date": raw["incident_date"],
        "reported_at": raw.get("reported_at"), "garage_id": raw.get("garage_id"),
        "description": raw.get("description", ""),
        "declarations": raw.get("declarations") or {},
        "documents_submitted": raw.get("documents_submitted") or [],
        "estimate": raw.get("estimate") or [],
        "status": raw["status"],
    }


def init_db():
    """Create tables if needed; seed only when the database is empty, so data
    survives restarts."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = conn()
    try:
        ensure_schema(db)
        empty = db.execute("SELECT COUNT(*) AS n FROM claims").fetchone()["n"] == 0
    finally:
        db.close()
    if empty:
        _seed()


def reset_db():
    """POST /api/admin/reset: back to exactly the seed data."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = conn()
    try:
        db.executescript("DROP TABLE IF EXISTS events; DROP TABLE IF EXISTS claims;"
                         "DROP TABLE IF EXISTS policies; DROP TABLE IF EXISTS garages;"
                         "DROP TABLE IF EXISTS outbox; DROP TABLE IF EXISTS sla_runs;"
                         "DROP TABLE IF EXISTS claim_idempotency;")
        db.commit()
    finally:
        db.close()
    _seed()


# --- Row helpers --------------------------------------------------------------

def row_to_claim(row):
    if row is None:
        return None
    claim = dict(row)
    for field in ("declarations", "documents_submitted", "estimate", "flags", "missing_documents"):
        claim[field] = json.loads(claim.get(field) or "null")
    if claim.get("documents_submitted") is None:
        claim["documents_submitted"] = []
    if claim.get("estimate") is None:
        claim["estimate"] = []
    claim["estimate_total_inr"] = sum(int(l.get("amount_inr") or 0) for l in claim["estimate"])
    return claim


def get_policy(db, policy_no):
    row = db.execute("SELECT * FROM policies WHERE policy_no = ?", (policy_no,)).fetchone()
    return dict(row) if row else None


def get_garage(db, garage_id):
    if not garage_id:
        return None
    row = db.execute("SELECT * FROM garages WHERE garage_id = ?", (garage_id,)).fetchone()
    return dict(row) if row else None


def with_network(policy, garage):
    """The engine needs the garage's network flag (rule R7); pass it alongside."""
    if policy:
        policy = dict(policy)
        policy["_garage_network"] = bool(garage and garage["network"])
    return policy


def get_claim(db, claim_id):
    row = db.execute("SELECT * FROM claims WHERE claim_id = ?", (claim_id,)).fetchone()
    return row_to_claim(row)


def get_all_claims(db):
    return [row_to_claim(r) for r in db.execute("SELECT * FROM claims").fetchall()]


def get_events(db, claim_id, visibility=None):
    if visibility:
        rows = db.execute(
            "SELECT * FROM events WHERE claim_id = ? AND visibility = ? ORDER BY ts, id",
            (claim_id, visibility)).fetchall()
    else:
        rows = db.execute("SELECT * FROM events WHERE claim_id = ? ORDER BY ts, id",
                          (claim_id,)).fetchall()
    return [dict(r) for r in rows]


def next_claim_id(db):
    row = db.execute(
        "SELECT claim_id FROM claims WHERE claim_id LIKE 'CL-%' "
        "ORDER BY CAST(SUBSTR(claim_id, 4) AS INTEGER) DESC LIMIT 1").fetchone()
    highest = int(row["claim_id"][3:]) if row else 100
    return f"CL-{highest + 1:04d}"


def get_idempotent(db, key):
    """(claim_id, response_json) filed under this draft key, or None."""
    row = db.execute("SELECT claim_id, response_json FROM claim_idempotency "
                     "WHERE idempotency_key = ?", (key,)).fetchone()
    return (row["claim_id"], row["response_json"]) if row else None


def store_idempotent(db, key, claim_id, response):
    db.execute("INSERT OR REPLACE INTO claim_idempotency VALUES (?,?,?,?)",
               (key, claim_id, json.dumps(response, ensure_ascii=False), now_ist()))


# --- outbox (B4) --------------------------------------------------------------

def enqueue_outbox(db, claim_id, ts, template, recipient, subject, body):
    """Queue a notification. The dedupe key makes the same template for the same
    claim at the same timestamp a no-op, so a repeated SLA run cannot duplicate
    an action for the same `now`."""
    key = f"{claim_id}:{template}:{ts}"
    cur = db.execute(
        "INSERT OR IGNORE INTO outbox "
        "(claim_id, ts, template, recipient, subject, body, status, dedupe_key) "
        "VALUES (?,?,?,?,?,?,'PENDING',?)",
        (claim_id, ts, template, recipient, subject, body, key))
    return cur.rowcount > 0


def get_outbox(db, claim_id=None):
    if claim_id:
        rows = db.execute("SELECT * FROM outbox WHERE claim_id = ? ORDER BY id", (claim_id,))
    else:
        rows = db.execute("SELECT * FROM outbox ORDER BY id DESC")
    return [dict(r) for r in rows]


def mark_sla_action(db, claim_id, action, now_ts):
    """Record that the SLA job ran this action at this `now`. Returns False when
    it had already run, so the same `now` can never act twice on one claim."""
    cur = db.execute(
        "INSERT OR IGNORE INTO sla_runs (claim_id, action, now_ts) VALUES (?,?,?)",
        (claim_id, action, now_ts))
    return cur.rowcount > 0


def run_engine_for_claim(db, claim):
    """Run the triage engine for a claim dict using current database state."""
    policy = get_policy(db, claim["policy_no"])
    garage = get_garage(db, claim.get("garage_id"))
    skip_ncb = claim.get("ncb_decision") == "continue"
    engine = rules.evaluate_claim(with_network(policy, garage), claim, get_all_claims(db),
                                  skip_ncb=skip_ncb)
    return engine, policy, garage
