"""AGY's per-session title command reports state without changing global hooks.

Contract: https://antigravity.google/docs/cli/statusline/
The title command receives the same JSON as the status line command.
"""
import json
import os
import re
import sys

from . import store


def main():
    row = store.get(os.environ.get("SCL_ID", ""))
    if not row or row["kind"] != "agy":
        return 0
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(data, dict):
        return 0
    changes = {}
    sid = data.get("conversation_id") or data.get("session_id")
    if isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid) and sid != row["sid"]:
        changes["sid"] = sid
        store.set_status(row["id"], "idle", "agy")
    title = data.get("conversation_title")
    if isinstance(title, str) and store.clean(title) and row["tsrc"] != "user":
        changes.update(title=store.clean(title)[:80], tsrc="agent")
    if changes:
        row = store.update(row["id"], **changes) or row
    state = data.get("agent_state")
    status = {"working": "working", "tool_use": "working", "reviewing": "waiting",
              "authenticating": "waiting", "error": "waiting",
              "idle": "idle", "initializing": "idle"}.get(state)
    if data.get("tool_confirmation_pending") is True:
        status = "waiting"
    if status:
        if not store.hooked(row["id"]):
            store.hooked(row["id"], True)
        store.report_state(row["id"], status, "agy")
    print(store.clean(row["title"]) if row["title"] != "new chat" else "agy")
    return 0
