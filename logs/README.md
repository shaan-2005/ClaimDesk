# Submission logs

This folder holds the evidence the buildathon asks for.

## AI session logs (OpenCode)

- `opencode-session-ses_d96f50656ffeLx2bNYIX214NH3.jsonl` — the **complete, unedited**
  session as stored by OpenCode: every message and every part (user turns, assistant
  text, reasoning, tool calls and tool results), one JSON object per line.
- `opencode-session-ses_d96f50656ffeLx2bNYIX214NH3.md` — a readable rendering of the
  same session (same content; the `.jsonl` is the canonical export).

To refresh the export before submitting (run from the repo root):

```powershell
python tools/export_opencode_session.py            # $OPENCODE_SESSION_ID, or the latest session for this repo
python tools/export_opencode_session.py --list     # see available sessions
```

The exporter only reads OpenCode's local store; it never edits the session.

## Test evidence

- `test-results.txt` — captured output of the four suites (rules, end-to-end, the
  judges' contract checker, and the Level 3 assistant's offline tool tests).
- `assistant-live-demo.md` — a real live conversation through `/api/assistant/chat`
  with the configured model, showing the tool log and the resulting claim.

## Notes

- The session log is large (several MB) because it includes full tool outputs
  (file reads, browser checks, test runs) — that is the point: it is unedited.
- No API key is present in these files. The key is read from the environment at
  runtime and was never printed or committed.
