"""`scl hook` - called by Claude Code and Codex hooks; turns events into a status."""
import json
import os
import sys

from . import store

ASKING = {"AskUserQuestion", "ExitPlanMode", "request_user_input"}
NEEDS_INPUT = {"permission_prompt", "elicitation_dialog", "elicitation_url_dialog",
               "agent_needs_input"}


def main():
    id_ = os.environ.get("SCL_ID")
    if not id_:
        return 0
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    row = store.get(id_)
    if not row or row["kind"] not in store.AGENTS:
        return 0
    ev = d.get("hook_event_name", "")
    if not store.hooked(id_):
        store.hooked(id_, True)
    if d.get("agent_id") and ev != "PermissionRequest":
        return 0  # subagent chatter; the main loop reports for itself
    changes = {}
    if d.get("session_id") and d["session_id"] != row["sid"]:
        changes["sid"] = d["session_id"]  # /clear, fork: follow the new id
    if row["tsrc"] == "auto" and ev == "UserPromptSubmit":
        title = " ".join((d.get("prompt") or "").split())[:60]
        if title and not title.startswith("/"):
            changes.update(title=title, tsrc="prompt")  # until Claude names it
    if changes:
        store.update(id_, **changes)

    if ev == "UserPromptSubmit":
        store.set_status(id_, "working")
    elif ev == "PreToolUse":
        tool = d.get("tool_name", "")
        if tool in ASKING:
            store.set_status(id_, "waiting", msg="asked a question")
        else:
            store.set_status(id_, "working", msg=tool)
    elif ev == "PostToolUse":
        store.set_status(id_, "working")
    elif ev == "PermissionRequest":
        store.set_status(id_, "waiting", msg=f"permission: {d.get('tool_name', '')}")
    elif ev == "Notification":
        kind = d.get("notification_type", "")
        if kind in NEEDS_INPUT:
            store.set_status(id_, "waiting", msg=d.get("message", ""))
        elif kind == "idle_prompt" and store.get_status(id_)["status"] == "working":
            store.set_status(id_, "done")
    elif ev == "Stop":
        store.set_status(id_, "done")  # the reply itself is not kept
    elif ev == "SessionStart" and d.get("source") != "compact":
        store.set_status(id_, "idle")
    elif ev == "SessionEnd":
        store.set_status(id_, "idle")
    return 0
