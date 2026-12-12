"""Export an OpenCode session to submission logs (JSONL + readable Markdown).

The buildathon asks for "AI session logs, exported from OpenCode, complete and
unedited". This script reads OpenCode's local SQLite store and writes the full
session exactly as stored: every user turn, assistant text, reasoning block and
tool call/result, in order. It only reads; it never modifies the store.

Usage (from the repo root):
    python tools/export_opencode_session.py                 # $OPENCODE_SESSION_ID or latest for this repo
    python tools/export_opencode_session.py <session_id>
    python tools/export_opencode_session.py --list

Output: logs/opencode-session-<id>.jsonl and logs/opencode-session-<id>.md
"""
import datetime as dt
import json
import os
import sqlite3
import sys

DEFAULT_DB = os.path.expanduser(r"~/.local/share/opencode/opencode.db")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTDIR = os.path.join(REPO, "logs")


def db_path():
    return os.environ.get("OPENCODE_DB") or DEFAULT_DB


def connect():
    uri = "file:" + db_path().replace("\\", "/") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def pick_session(con, arg=None):
    cur = con.cursor()
    if arg:
        row = cur.execute("select * from session_v2 where id=?", (arg,)).fetchone()
        if row:
            return dict(row)
        row = cur.execute("select * from session_v2 where id like ?", (arg + "%",)).fetchone()
        if row:
            return dict(row)
        raise SystemExit(f"No session matches {arg!r}")

    env = os.environ.get("OPENCODE_SESSION_ID")
    if env:
        row = cur.execute("select * from session_v2 where id=?", (env,)).fetchone()
        if row:
            return dict(row)

    # Latest session whose working directory is this repo.
    row = cur.execute(
        "select * from session_v2 where replace(directory, '/', '\\') = ? "
        "order by time_updated desc limit 1", (REPO.replace("/", "\\"),)
    ).fetchone()
    if not row:
        row = cur.execute("select * from session_v2 order by time_updated desc limit 1").fetchone()
    return dict(row)


def ts(ms):
    if not ms:
        return ""
    return dt.datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d %H:%M:%S")


def fence(text, lang=""):
    text = "" if text is None else str(text)
    ticks = "```"
    while ticks in text:
        ticks += "`"
    return ticks + lang + "\n" + text + ("\n" if not text.endswith("\n") else "") + ticks


def part_text(part):
    """Human-readable text for one part's data."""
    data = part["data"]
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            data = {}
    if not isinstance(data, dict):
        data = {}
    ptype = part["type"]
    if ptype in ("text", "reasoning"):
        return data.get("text", "")
    if ptype == "tool":
        state = data.get("state") or {}
        pieces = []
        inp = state.get("input")
        if inp:
            pieces.append("input:\n" + json.dumps(inp, ensure_ascii=False, indent=2))
        content = state.get("content") or []
        out = []
        for c in content:
            if isinstance(c, dict):
                if c.get("text"):
                    out.append(c["text"])
                elif c.get("type"):
                    out.append(json.dumps(c, ensure_ascii=False))
            else:
                out.append(str(c))
        output = state.get("output")
        if output and not out:
            out.append(output if isinstance(output, str) else json.dumps(output, ensure_ascii=False))
        if out:
            pieces.append("output:\n" + "\n".join(out))
        if state.get("status"):
            pieces.append("status: " + str(state["status"]))
        return "\n\n".join(pieces)
    return json.dumps(data, ensure_ascii=False)


def export(session, con):
    sid = session["id"]
    cur = con.cursor()
    messages = cur.execute(
        "select * from session_message where session_id=? order by seq", (sid,)
    ).fetchall()

    os.makedirs(OUTDIR, exist_ok=True)
    jsonl_path = os.path.join(OUTDIR, f"opencode-session-{sid}.jsonl")
    md_path = os.path.join(OUTDIR, f"opencode-session-{sid}.md")

    n_parts = 0
    with open(jsonl_path, "w", encoding="utf-8", newline="\n") as jf:
        for m in messages:
            parts = cur.execute(
                "select * from session_part where message_id=? order by ordinal", (m["id"],)
            ).fetchall()
            n_parts += len(parts)
            record = {
                "seq": m["seq"],
                "id": m["id"],
                "type": m["type"],
                "time_created": m["time_created"],
                "data": json.loads(m["data"]),
                "parts": [{
                    "ordinal": p["ordinal"],
                    "type": p["type"],
                    "call_id": p["call_id"],
                    "time_created": p["time_created"],
                    "data": json.loads(p["data"]),
                } for p in parts],
            }
            jf.write(json.dumps(record, ensure_ascii=False) + "\n")

    meta = json.loads(session.get("model") or "{}")
    with open(md_path, "w", encoding="utf-8", newline="\n") as md:
        md.write("# ClaimDesk — OpenCode session log\n\n")
        md.write(f"- **Session ID:** `{sid}`\n")
        md.write(f"- **Title:** {session.get('title') or '(untitled)'}\n")
        md.write(f"- **Directory:** `{session.get('directory')}`\n")
        md.write(f"- **Model:** `{meta.get('id', '?')}` (provider `{meta.get('providerID', '?')}`)\n")
        md.write(f"- **Created:** {ts(session.get('time_created'))}\n")
        md.write(f"- **Exported:** {dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        md.write(f"- **Messages:** {len(messages)} · **Parts:** {n_parts}\n\n")
        md.write("> This is the complete, unedited transcript as stored by OpenCode "
                 "(user turns, assistant text, reasoning and tool calls/results). "
                 "The canonical machine-readable copy is the matching `.jsonl` file.\n\n")
        md.write("---\n\n")

        for m in messages:
            data = json.loads(m["data"])
            mtype = m["type"]
            parts = cur.execute(
                "select * from session_part where message_id=? order by ordinal", (m["id"],)
            ).fetchall()

            if mtype == "user":
                label = "USER"
            elif mtype == "assistant":
                label = "ASSISTANT"
            else:
                label = mtype.upper()
            md.write(f"## [{m['seq']}] {label} · {ts(m['time_created'])}\n\n")

            if mtype == "user":
                text = (data.get("metadata") or {}).get("displayText")
                if not text:
                    text = "\n".join(part_text(p) for p in parts if p["type"] == "text")
                md.write((text or "_(empty)_") + "\n\n")
                continue

            if mtype in ("model-switched", "idle"):
                md.write(f"_{json.dumps(data, ensure_ascii=False)}_\n\n")
                continue

            if mtype == "compaction":
                md.write("_Context compaction occurred here._\n\n")
                continue

            if mtype == "synthetic":
                src = (data.get("metadata") or {}).get("source", "synthetic")
                md.write(f"_Synthetic message ({src})._\n\n")
                body = "\n".join(part_text(p) for p in parts)
                if body.strip():
                    md.write(fence(body, "text") + "\n\n")
                continue

            for p in parts:
                ptype = p["type"]
                pdata = json.loads(p["data"])
                if ptype == "reasoning":
                    md.write("**Reasoning**\n\n")
                    md.write(fence(pdata.get("text", ""), "text") + "\n\n")
                elif ptype == "text":
                    md.write(fence(pdata.get("text", ""), "markdown") + "\n\n")
                elif ptype == "tool":
                    state = pdata.get("state") or {}
                    name = pdata.get("name", "tool")
                    status = state.get("status", "?")
                    md.write(f"**Tool call: `{name}`** ({status})\n\n")
                    md.write(fence(part_text(p), "text") + "\n\n")
                else:
                    md.write(fence(json.dumps(pdata, ensure_ascii=False, indent=2), "json") + "\n\n")
            md.write("---\n\n")

    return jsonl_path, md_path, len(messages), n_parts


def main():
    con = connect()
    if "--list" in sys.argv:
        for r in con.execute("select id, title, directory, time_updated from session_v2 "
                             "order by time_updated desc"):
            print(r["id"], "|", (r["title"] or "")[:50], "|", r["directory"])
        return
    arg = next((a for a in sys.argv[1:] if not a.startswith("--")), None)
    session = pick_session(con, arg)
    jsonl, md, nmsg, nparts = export(session, con)
    print(f"session : {session['id']}  ({session.get('title')})")
    print(f"messages: {nmsg}  parts: {nparts}")
    print(f"wrote   : {jsonl}")
    print(f"wrote   : {md}")
    con.close()


if __name__ == "__main__":
    main()
