"""Reading an agent's state off its screen."""
import os
import re
import socket

from . import store

# What a terminal agent prints while busy / while asking. Read off the screen,
# so it also works for agents the hooks cannot reach.
RE_WORKING = re.compile(r"esc to interrupt|ctrl\+c to interrupt", re.I)
RE_WAITING = re.compile(
    r"Do you want to |❯\s*1\.\s*Yes|\(y/n\)|\[y/N\]|\[Y/n\]|Allow (once|always)"
    r"|Enter to (select|confirm)|waiting for your (input|approval)"
    r"|Would you like to |›\s*1\.\s*Yes|enter confirm · esc", re.I)
RE_LIMIT = re.compile(
    r"hit your (\w+ )?limit|usage limit reached|limit reached\s*\S?\s*resets"
    r"|out of extra usage|limit will reset|reached your usage limit", re.I)


def seen(text):
    if RE_WORKING.search(text):
        return "working"
    if RE_WAITING.search(text):
        return "waiting"
    return None


def limit(text):
    return bool(RE_LIMIT.search(text))


def clean_title(t, cwd=""):
    t = re.sub(r"^[^\w/~\[(]+", "", t or "").strip()
    folder = os.path.basename(cwd.rstrip("/"))
    if folder and t.endswith(" | " + folder):  # Codex: "<title> | <folder>"
        t = t[:-len(folder) - 3].strip()
    if (not t or t.lower() in ("claude", "claude code", "codex", "openai codex")
            or t == socket.gethostname() or t == folder):
        return ""
    return t


def follow(r, p):
    """Keep a row's title and folder in step with its pane."""
    if r["kind"] == "shell":
        if p["path"]:  # follow the terminal's cd
            name = f"term {os.path.basename(p['path']) or '/'}"
            auto = r["tsrc"] == "auto"
            if p["path"] != r["cwd"] or (auto and name != r["title"]):
                store.update(r["id"], cwd=p["path"], **({"title": name} if auto else {}))
                r["cwd"] = p["path"]
                r["title"] = name if auto else r["title"]
        return
    # Agent chats take the agent's own title once; others follow theirs.
    if r["tsrc"] in ("auto", "prompt"):
        agent = r["kind"] in store.AGENTS
        t = clean_title(p["title"], p["path"] if r["kind"] == "codex" else "")[:80]
        echo = r["tsrc"] == "prompt" and t.rstrip(".…").lower().startswith(
            r["title"][:20].lower())
        if agent and t.endswith(("...", "…")):
            echo = True  # a cut-off line is the prompt being echoed, not a title
        if t and t != r["title"] and not echo:
            src = "agent" if agent else "auto"
            store.update(r["id"], title=t, tsrc=src)
            r["title"], r["tsrc"] = t, src
