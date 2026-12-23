"""Reading an agent's state off its screen."""
import os
import re
import socket
import subprocess
import time

from . import store

# What a terminal agent prints while busy / while asking. Read off the screen,
# so it also works for agents the hooks cannot reach: one typed by hand into a
# terminal tab, or one running over ssh. tests/test_track.py checks these
# against screens saved from the real agents; update those when a UI changes.
RE_WORKING = re.compile(r"esc to interrupt|ctrl\+c to interrupt", re.I)
# The agent's own busy line, "• Working (40m 57s • esc to interrupt)". It
# carries a running clock, so prose cannot pass for it, and it may sit higher
# up: Codex 0.179 draws a tip, the composer and a wrapped model line under it.
RE_BUSY_LINE = re.compile(
    r"\(\s*(?:\d+[hms]\s*)+[•·][^()\n]*\b(?:esc|ctrl\+c) to interrupt\)", re.I)
# AGY (1.6) says neither: its busy line starts with a braille spinner frame,
# "⣽ 7/8 steps · Generating...", with its plan list, the prompt box and a
# background-task row drawn underneath, so it can sit far up the screen.
RE_SPINNER = re.compile(r"^\s*[\u2801-\u28ff] +\S", re.M)
# A question box is told by its shape, not its words: a cursor on one of the
# choices, and the key hints underneath. Both are needed, so neither a typed
# "❯ 1. foo" nor a reply saying "esc to cancel" looks like one.
RE_CURSOR = re.compile(r"^[\s│]*[❯›]\s+\S", re.M)
RE_FOOTER = re.compile(r"esc to cancel|enter to (select|confirm)|enter confirm · esc", re.I)
# plain yes/no prompts of other programs
RE_YESNO = re.compile(r"\(y/n\)|\[y/N\]|\[Y/n\]|Allow (once|always)", re.I)
RE_LIMIT = re.compile(
    r"hit your (\w+ )?limit|usage limit reached|limit reached\s*\S?\s*resets"
    r"|out of extra usage|limit will reset|reached your usage limit", re.I)
SHELLS = ("bash", "zsh", "fish", "sh", "dash", "ksh", "tcsh", "csh", "nu")
AGENT_CMDS = store.AGENTS


def dialog(text):
    """Is a question box open at the bottom of this screen?

    Its key hints are the last thing on the screen, with the cursor on a
    choice somewhere above them."""
    lines = text.splitlines()[-15:]
    for n in range(max(0, len(lines) - 3), len(lines)):
        if RE_FOOTER.search(lines[n]) and not RE_CURSOR.match(lines[n]):
            if any(RE_CURSOR.match(x) for x in lines[:n]):
                return True
    return bool(RE_YESNO.search("\n".join(lines[-4:])))


RE_SGR = re.compile(r"\x1b\[[0-9;:]*m")
RE_PROMPT = re.compile(r"^[❯›](?:[ \xa0]|$)")  # bare when only spaces were typed


def _prompt_line(plain):
    """Index of the agent's input line among these non-empty screen lines,
    if it has text on it."""
    at = next((n for n in range(len(plain) - 1, -1, -1) if RE_PROMPT.match(plain[n])), None)
    if at is None or not plain[at][1:].strip():
        return None
    if plain[at][0] == "❯" and not (at and plain[at - 1].lstrip().startswith("─")):
        return None  # Claude's box sits under a rule; this is an old message
    if plain[at][0] == "›" and at < len(plain) - 6:
        return None
    return at


def maybe_draft(text):
    """Cheap test on the plain screen: is there text on the input line?
    draft() then needs the same screen with its colours, to tell typed text
    from the hint an empty prompt shows."""
    return _prompt_line([l for l in text.splitlines() if l.strip()]) is not None and not dialog(text)


def _dim(codes):
    """Whether text is dim after these colour codes."""
    dim = False
    for code in codes:
        ps = code[2:-1].replace(":", ";").split(";")
        n = 0
        while n < len(ps):
            if ps[n] in ("38", "48", "58"):  # a colour: skip its numbers
                n += 3 if ps[n + 1:n + 2] == ["5"] else 5
                continue
            if ps[n] in ("", "0", "22"):
                dim = False
            elif ps[n] == "2":
                dim = True
            n += 1
    return dim


def draft(raw):
    """Text typed into the agent's prompt and not sent. `raw` is the screen
    with its colour codes: the hint an empty prompt shows ("Try ...",
    "Ask Codex to do anything") is dim, typed text is not."""
    lines = [l for l in raw.splitlines() if RE_SGR.sub("", l).strip()]
    plain = [RE_SGR.sub("", l) for l in lines]
    at = _prompt_line(plain)
    if at is None or dialog("\n".join(plain)):
        return False
    after = lines[at].split(plain[at][0], 1)[1]
    lead = re.match(r"(?:\x1b\[[0-9;:]*m|[ \xa0])*", after).group(0)
    return not _dim(RE_SGR.findall(lead))


def seen(text):
    """waiting / working / None from the bottom of a screen. An agent's
    status line and question box sit at the very bottom, so older text
    further up does not count. An open question wins: the agent is not
    getting anywhere until it is answered."""
    if dialog(text):
        return "waiting"
    lines = text.splitlines()
    if RE_WORKING.search("\n".join(lines[-8:])) or RE_BUSY_LINE.search("\n".join(lines[-16:])) \
            or RE_SPINNER.search(text):
        return "working"
    return None


# How long an agent that said "working" itself (hook, AGY report) may go
# without a recognized busy line before scl decides the turn is over. Its own
# Stop/idle report is what normally ends a turn; this only covers one that
# never comes (an interrupt, a lost hook).
TOLD_QUIET = 60


def quiet_done(st, hooked, old, quiet=4):
    """Nothing recognizable on the screen (seen() gave None): does that end
    the current turn? None from seen() means no marker was found, not that
    the agent has finished, so the agent's own "working" outlasts it."""
    if st["status"] == "working":
        told = hooked and st["src"] not in ("screen", "scl", "seen", "")
        return old > (TOLD_QUIET if told else quiet)
    return st["status"] == "waiting" and st["src"] == "screen" and old > quiet


def at_prompt(r, p):
    """A terminal tab with nothing running in it: just the shell."""
    return r["kind"] == "shell" and p["cmd"] in SHELLS


_fg = {}  # pane -> (program name, tty, checked at, agent); short-lived ps cache


def _agent_from_ps(tty):
    """Look at the command lines of what runs in front on a terminal."""
    try:
        # one -o each: macOS reads "stat=,args=" as a single column
        out = subprocess.run(["ps", "-o", "stat=", "-o", "args=", "-t",
                              tty.replace("/dev/", "")],
                             capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        stat, _, args = line.strip().partition(" ")
        words = args.split()
        if "+" not in stat or not words:  # + marks the foreground programs
            continue
        name = os.path.basename(words[0]).lstrip("-")
        if name in AGENT_CMDS:
            return name
        if name.startswith("codex-"):  # codex-aarch64-apple-darwin
            return "codex"
        if name in ("node", "bun", "deno") and len(words) > 1:  # node .../bin/codex
            script = os.path.basename(words[1])
            if script in AGENT_CMDS:
                return script
        # run through node, or under the name of its version file
        m = re.search(r"/claude/versions/|claude-code|@openai/codex|/codex[-/]", args)
        if m:
            return "codex" if "codex" in m.group(0) else "claude"
    return None


def agent_in(r, p):
    """The agent typed by hand into a terminal tab ("claude", "codex"), told
    by the program running in front there. None if there is none.

    tmux's name for that program is enough on Linux. On macOS Claude shows
    up under its version number ("2.1.34"), and an npm install shows up as
    "node", so anything unfamiliar is looked up with ps and briefly cached."""
    if r["kind"] != "shell" or p["cmd"] in SHELLS:
        _fg.pop(p["pane"], None)
        return None
    if p["cmd"] in AGENT_CMDS:
        _fg.pop(p["pane"], None)
        return p["cmd"]
    key = (p["cmd"], p.get("tty", ""))
    cached, now = _fg.get(p["pane"]), time.monotonic()
    if not cached or cached[:2] != key or now - cached[2] >= 5:
        if len(_fg) > 500:
            _fg.clear()
        agent = _agent_from_ps(key[1]) if key[1] else None
        cached = (*key, now, agent)
        _fg[p["pane"]] = cached
    return cached[3]


def limit(text):
    """A usage-limit notice in the last few lines. (A reply that merely ends
    by talking about limits can still look like one.)"""
    return bool(RE_LIMIT.search("\n".join(text.splitlines()[-10:])))


def clean_title(t, cwd=""):
    t = re.sub(r"^[^\w/~\[(]+", "", t or "").strip()
    folder = os.path.basename(cwd.rstrip("/"))
    if folder and t.endswith(" | " + folder):  # Codex: "<title> | <folder>"
        t = t[:-len(folder) - 3].strip()
    if (not t or t.lower() in ("claude", "claude code", "codex", "openai codex", "agy", "antigravity")
            or t == socket.gethostname() or t == folder):
        return ""
    return t


def follow(r, p):
    """Keep a row's title and folder in step with its pane."""
    if r["kind"] == "shell":
        if p["path"]:  # follow the terminal's cd
            folder = os.path.basename(p["path"]) or "/"
            name = f"term {folder}"
            agent = agent_in(r, p)
            if agent:  # an agent is running in it: show what it is doing
                name = clean_title(p["title"], p["path"])[:80] or f"{agent} {folder}"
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
