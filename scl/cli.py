"""Command line entry points."""
import argparse
import glob
import json
import math
import os
import shlex
import signal
import sys
import time

import subprocess

from . import attachments, mux, remote, store, track


def cmd_ui(a):
    if os.environ.get("TMUX", "").find(f"/{mux.SOCK},") >= 0:
        sys.exit("scl is already running in this terminal (leader w to reach the panel)")
    cwd = os.path.abspath(a.dir or os.getcwd())
    if not os.path.isdir(cwd):
        sys.exit(f"scl: no such directory: {cwd}")
    mux.ensure_server()
    mux.reap_uis()
    project = store.project_of(cwd) if a.project == "." else a.project or ""
    if a.account and a.account not in store.accounts():
        sys.exit(f"scl: unknown account {a.account} (see: scl accounts)")
    args = " ".join(shlex.quote(x) for x in (
        "--project", project, "--account", a.account or "", "--open", a.open or ""))
    try:
        cols, rows = os.get_terminal_size()
    except OSError:
        cols, rows = 0, 0
    if cols < 40 or rows < 10:
        cols, rows = 200, 50
    name = mux.create_ui(cwd, args, cols, rows)
    if a.no_attach:
        print(name)
        return 0
    os.execvpe("tmux", ["tmux", "-u", "-L", mux.SOCK, "attach-session", "-t",
                        f"={name}"], mux.env())


def cmd_blank(a):
    lead = store.config()["leader"]
    text = ["no chat open", "", "n      new chat", "N      new chat in a folder",
            "R      new chat on a remote machine", "A      Claude, Codex, AGY or DeepSeek",
            "t      terminal tab here", "T      terminal in a folder or on a remote",
            "enter  open the selected chat", "?      all keys", "",
            f"{lead} w   jump between panel and chat"]

    def draw(*_):
        try:
            cols, rows = os.get_terminal_size()
        except OSError:
            cols, rows = 80, 24
        out = "\033[2J\033[H\033[?25l" + "\n" * max(0, rows // 2 - len(text))
        pad = " " * max(0, cols // 2 - 16)
        out += "\n".join(f"{pad}\033[{'1' if i == 0 else '2'}m{t}\033[0m"
                         for i, t in enumerate(text))
        sys.stdout.write(out)
        sys.stdout.flush()

    signal.signal(signal.SIGWINCH, draw)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    draw()
    while True:
        signal.pause()


def cmd_sidebar(a):
    from . import sidebar
    return sidebar.run(a.project, a.account, a.open)


def cmd_hook(a):
    from . import hook
    try:
        return hook.main()
    except Exception as e:  # a hook must never get in the agent's way
        store.log(f"hook: {e!r}")
        return 0


def cmd_agy_status(a):
    from . import agy
    try:
        return agy.main()
    except Exception as e:
        store.log(f"agy status: {e!r}")
        return 0


# Words after `claude` / `codex` that are not a chat: run those untouched.
NOT_A_CHAT = {
    "claude": {"mcp", "plugin", "plugins", "update", "upgrade", "doctor", "install",
               "config", "setup-token", "auth", "login", "logout", "agents",
               "migrate-installer", "remote-control", "auto-mode", "project"},
    "codex": {"agents", "exec", "e", "review", "login", "logout", "mcp", "plugin",
              "app-server", "remote-control", "completion", "update", "doctor",
              "sandbox", "debug", "apply", "a", "queue", "archive", "delete",
              "migrate-rollouts", "migrate-nfs-db", "unarchive", "cloud",
              "exec-server", "features", "help"},
    "agy": {"acp", "agents", "agent", "agentview", "changelog", "conversations",
            "help", "install", "login", "logout", "mcp", "mic-serve", "models",
            "plugin", "plugins", "remote-control", "server", "update", "usage"},
}
SHELL_INIT = """# scl: agent commands in an scl terminal tab start tracked chats
claude() {{ {scl} claude --typed "$@"; }}
codex() {{ {scl} codex --typed "$@"; }}
agy() {{ {scl} agy --typed "$@"; }}
"""


def _typed_account(agent, args):
    """For `claude ...` typed by hand: the scl account it would log in as,
    or None when it should simply run as typed (not a chat, or a login scl
    does not know)."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return None
    if any(x.split("=", 1)[0] in ("-p", "--print", "--prompt", "-h", "--help", "-v", "--version",
                                  "--settings") for x in args):
        return None
    if args and args[0] in NOT_A_CHAT[agent]:
        return None
    var = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}.get(agent)
    want = os.path.realpath(os.path.expanduser(
        (os.environ.get(var) if var else None) or store.AGENT_DIR[agent]))
    for name, d, ag in store._accounts():
        if ag == agent and os.path.realpath(d) == want and not store.account_env(name):
            return name
    return None


def cmd_claude(a):
    """Inside a terminal tab: run Claude (or Codex) here as a tracked chat."""
    import subprocess
    import uuid
    id_ = os.environ.get("SCL_ID")
    row = store.get(id_) if id_ else None
    if getattr(a, "typed", False):
        # reached through the shell function of `scl shell-init`
        agent = a.agent or "claude"
        a.account = _typed_account(agent, a.args) if row and row["kind"] == "shell" else None
        if not a.account:
            real = shlex.split(store.config()[f"{agent}_cmd"]) + a.args
            try:
                os.execvp(real[0], real)
            except OSError as e:
                sys.exit(f"scl: cannot run {real[0]}: {e}")
    if not row or not sys.stdin.isatty():
        sys.exit(f"scl {a.agent or 'claude'}: run this at the prompt of an scl terminal tab")
    accs = store.accounts()
    # `scl claude` / `scl codex` name the agent; -a ACCOUNT alone lets the
    # account decide
    acct = a.account or store.default_account(a.agent or "claude")
    if acct not in accs:
        sys.exit(f"scl: no {a.agent} account (see: scl accounts)" if not acct
                 else f"scl: unknown account {acct}")
    agent = store.agent_of(acct)
    cwd = os.getcwd()
    n = 0
    while n < len(a.args) and a.args[n].startswith("@"):
        n += 1               # leading @names are presets: scl claude @yolo
    flags, err = store.expand_flags(" ".join(a.args[:n]), acct)
    if err:
        sys.exit(f"scl: {err}")
    args = mux.split_flags(flags) + a.args[n:]
    row = store.update(id_, kind=agent, account=acct, cwd=cwd,
                       project=store.project_of(cwd), title="new chat",
                       tsrc="auto", sid=str(uuid.uuid4()) if agent == "claude" else "")
    store.set_status(id_, "idle", "scl")
    own = not any(x.split("=", 1)[0] in ("-r", "--resume", "-c", "--continue", "resume",
                                       "--conversation") for x in args)
    cmd = shlex.split(mux.agent_cmd(row, False, session=own))
    if agent == "codex" and args[:1] in (["resume"], ["fork"]):
        # a codex subcommand goes right after the program name
        at = cmd.index("-c") if "-c" in cmd else len(cmd)
        cmd = cmd[:at] + args + cmd[at:]
    else:
        cmd += args
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        rc = subprocess.call(cmd)
    finally:
        # back to a terminal tab; keep the conversation as a closed chat
        row = store.get(id_) or row
        if mux.resumable(row) and row["title"] != "new chat":
            store.add(project=row["project"], account=acct, kind=agent,
                      title=row["title"], tsrc=row["tsrc"], cwd=cwd,
                      sid=row["sid"], state="closed")
        store.update(id_, kind="shell", account="-", tsrc="auto", sid="",
                     title=f"term {os.path.basename(cwd) or '/'}")
        store.set_status(id_, "idle", "scl")
    return rc


def cmd_exec(argv):
    """`scl _exec ACCOUNT -- cmd ...`: run cmd with the account's env file."""
    if len(argv) < 3 or argv[1] != "--":
        sys.exit("usage: scl _exec ACCOUNT -- command ...")
    os.environ.update(store.account_env(argv[0]))
    try:
        os.execvp(argv[2], argv[2:])
    except OSError as e:
        sys.exit(f"scl: cannot run {argv[2]}: {e}")


def _filtered(a):
    rows = store.load()
    if a.project:
        want = store.project_of(os.getcwd()) if a.project == "." else a.project
        rows = [r for r in rows if r["project"] == want]
    if not a.all:
        rows = [r for r in rows if r["state"] == "open"]
    return rows


def cmd_ls(a):
    rows = _filtered(a)
    if not rows:
        print("no chats" + (f" in {a.project}" if a.project else "")
              + ("" if a.all else " open (-a shows closed ones too)"))
        return 0
    print(f"{'ID':7}{'PROJECT':15}{'ACCT':9}{'STATE':9}{'UPDATED':17}TITLE")
    for r in sorted(rows, key=lambda r: -int(r["updated"] or 0)):
        st = store.get_status(r["id"])["status"] if r["state"] == "open" else "closed"
        when = time.strftime("%b %d %H:%M", time.localtime(int(r["updated"] or 0)))
        print(f"{r['id']:7}{r['project'][:14]:15}{r['account'][:8]:9}{st:9}{when:17}"
              f"{r['title'][:60]}")
    return 0


def cmd_resume(a):
    if not a.id:
        a.all = True
        rows = [r for r in _filtered(a) if r["state"] != "open"]
        if not rows:
            print("nothing to resume")
            return 0
        for r in sorted(rows, key=lambda r: -int(r["updated"] or 0)):
            when = time.strftime("%b %d %H:%M", time.localtime(int(r["updated"] or 0)))
            print(f"{r['id']:7}{r['project'][:14]:15}{when:15}{r['title'][:60]}")
        print("\nscl resume <id>")
        return 0
    row = store.get(a.id)
    if not row:
        sys.exit(f"scl: no chat {a.id}")
    a.open, a.dir, a.account, a.no_attach = a.id, None, None, False
    a.project = a.project or row["project"]
    return cmd_ui(a)


def cmd_new(a):
    mux.ensure_server()
    accs = store.accounts()
    acct = a.account or store.default_account()
    if acct not in accs:
        sys.exit(f"scl: unknown account {acct}")
    kind = "ssh" if a.ssh else "shell" if a.shell else "claude"
    mux.pool_size(a.size)
    flags, err = store.expand_flags(a.flags, acct)  # --flags=@yolo
    if err:
        sys.exit(f"scl: {err}")
    r = mux.new_chat(a.project, acct,
                     os.path.abspath(os.path.expanduser(a.dir or os.getcwd())), kind, a.ssh or "",
                     a.title or "", flags)
    print(r["id"])
    return 0


def _login(name, d, agent):
    """Who an account is logged in as, as far as its files tell."""
    env = store.account_env(name)
    if env:
        host = env.get("ANTHROPIC_BASE_URL") or env.get("OPENAI_BASE_URL") or ""
        return f"key and settings in {store.env_file(name)}" + (f", {host}" if host else "")
    if agent == "codex":
        return "logged in" if (d / "auth.json").exists() else "not logged in?"
    if agent == "agy":
        return "AGY-managed login (agy login --status)"
    for f in (d / ".claude.json", d.parent / ".claude.json"):
        try:
            return json.loads(f.read_text()).get("oauthAccount", {}).get(
                "emailAddress", "") or "not logged in?"
        except (OSError, ValueError):
            continue
    return "not logged in?"


def cmd_accounts(a):
    store.init()
    if a.name == "rm":
        if a.config_dir not in store.accounts():
            sys.exit("usage: scl accounts rm NAME")
        store.remove_account(a.config_dir)
    elif a.name:
        agent = a.agent or "claude"
        if agent not in store.AGENTS:
            sys.exit(f"scl: agent is one of: {', '.join(store.AGENTS)}")
        if not remote.NAME.match(a.name):
            sys.exit("scl: an account name uses letters, digits, . _ -")
        store.add_account(a.name, a.config_dir or store.AGENT_DIR[agent], agent)
    for n, d, agent in store._accounts():
        print(f"{n:12}{agent:8}{str(d):30} {_login(n, d, agent)}")
    return 0


# What DeepSeek's guide says to set for Claude Code (api-docs.deepseek.com,
# "Use DeepSeek in Claude Code"). Edit ~/.scl/env/<account> to change models.
DEEPSEEK_ENV = {
    "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
    "ANTHROPIC_AUTH_TOKEN": "",
    "ANTHROPIC_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-flash",
    "CLAUDE_CODE_SUBAGENT_MODEL": "deepseek-flash",
    "CLAUDE_CODE_EFFORT_LEVEL": "max",
    "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "786432",
}


def cmd_deepseek(a):
    """Add an account that runs Claude Code on DeepSeek's models."""
    import getpass
    store.init()
    if not remote.NAME.match(a.name):
        sys.exit("scl: an account name uses letters, digits, . _ -")
    old = store.account_env(a.name)
    key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not key and sys.stdin.isatty():
        key = getpass.getpass("DeepSeek API key (not shown"
                              + (", enter keeps the saved one" if old else "") + "): ")
    key = key.strip() or old.get("ANTHROPIC_AUTH_TOKEN", "")
    if not key:
        sys.exit("scl: no key given (type it when asked, or set DEEPSEEK_API_KEY)")
    env = dict(DEEPSEEK_ENV, **old)
    env["ANTHROPIC_AUTH_TOKEN"] = key
    store.set_account_env(a.name, env)
    if a.name not in store.accounts():
        store.add_account(a.name, a.dir or "~/.claude-deepseek", "claude")
    print(f"account {a.name} added: Claude Code on DeepSeek's models.\n"
          f"  key and models: {store.env_file(a.name)} (only you can read it)\n"
          f"  use it:         A in the panel, or scl new -a {a.name}")
    return 0


def cmd_presets(argv):
    """Named flags. One name can mean something different for each agent
    (claude, codex) and for single accounts (deepseek, claude2 ...):

    scl presets                                   list
    scl presets yolo claude=--dangerously-skip-permissions \\
                     codex=--dangerously-bypass-approvals-and-sandbox \\
                     deepseek='--dangerously-skip-permissions --model x'
    scl presets fast --model haiku                for claude only
    scl presets -a codex low -c model_reasoning_effort=low
    scl presets rm NAME                           everywhere (-a WHERE: there)

    Use one with: the menu after n, scl new --flags=@yolo, scl claude @yolo"""
    store.init()
    places = list(store.AGENTS) + [n for n in store.accounts() if n not in store.AGENTS]
    where = None
    if argv[:1] in (["-a"], ["--agent"]) and len(argv) > 1:
        where, argv = argv[1], argv[2:]
        if where not in places:
            sys.exit(f"scl: -a takes one of: {', '.join(places)}")
    if argv[:1] in (["-h"], ["--help"]):
        print(cmd_presets.__doc__)
        return 0
    name = None
    if argv[:1] == ["rm"] and len(argv) == 2:
        for n, w, _ in store._presets():
            if n == argv[1] and where in (None, w):
                store.set_preset(n, w, "")
    elif argv:
        name, rest = argv[0], argv[1:]
        if not name.isidentifier():
            sys.exit("scl: a preset name uses letters, digits and _")
        pairs = [x.partition("=") for x in rest]
        if rest and where is None and all(k in places and eq for k, eq, _ in pairs):
            for k, _, v in pairs:        # yolo claude=... codex=... deepseek=...
                store.set_preset(name, k, v.strip())
        elif rest:
            store.set_preset(name, where or "claude", shlex.join(rest))
    rows = [r for r in store._presets() if name in (None, r[0])]
    last = None
    for n, w, f in rows:
        print(f"{n if n != last else '':12}{w:10}{f}")
        last = n
    if not rows:
        print(f"no preset {name}" if name else "no presets")
    return 0


def _codex_sessions(d):
    """(file, session id, folder, title, mtime) for each Codex conversation
    under one login."""
    names, first = {}, {}
    for fname, key, val, into in (("session_index.jsonl", "id", "thread_name", names),
                                  ("history.jsonl", "session_id", "text", first)):
        try:
            with open(d / fname, errors="replace") as fh:
                for line in fh:
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    if o.get(key) and o.get(val):
                        if into is names:
                            into[o[key]] = o[val]   # the latest name wins
                        else:
                            into.setdefault(o[key], o[val])
        except OSError:
            pass
    for f in glob.glob(str(d / "sessions" / "*" / "*" / "*" / "rollout-*.jsonl")):
        sid = cwd = said = ""
        try:
            with open(f, errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i > 80 or (sid and (said or sid in names or sid in first)):
                        break
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    p = o.get("payload") or {}
                    if o.get("type") == "session_meta":
                        sid, cwd = p.get("id") or p.get("session_id") or "", p.get("cwd", "")
                        if p.get("thread_source") not in (None, "user"):
                            sid = ""     # a helper agent's thread, not a chat
                            break
                    elif p.get("type") == "message" and p.get("role") == "user":
                        c = " ".join(x.get("text", "") for x in p.get("content") or []
                                     if isinstance(x, dict))
                        if c.strip() and not c.lstrip().startswith("<"):
                            said = c
        except OSError:
            continue
        title = " ".join(str(names.get(sid) or first.get(sid) or said).split())[:60]
        if sid and title:
            yield f, sid, cwd, title, os.path.getmtime(f)


def _claude_sessions(d):
    """(file, session id, folder, title, mtime) for each Claude conversation
    under one login."""
    for f in glob.glob(str(d / "projects" / "*" / "*.jsonl")):
        cwd = title = ""
        try:
            with open(f, errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i > 60 or (cwd and title):
                        break
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    cwd = cwd or o.get("cwd", "")
                    m = o.get("message") or {}
                    if not title and o.get("type") == "user" and not o.get("isMeta"):
                        c = m.get("content")
                        if isinstance(c, list):
                            c = " ".join(x.get("text", "") for x in c
                                         if isinstance(x, dict))
                        c = " ".join(str(c or "").split())
                        if c and not c.startswith("<"):
                            title = c[:60]
        except OSError:
            continue
        if title:
            yield f, os.path.basename(f)[:-6], cwd, title, os.path.getmtime(f)


def cmd_import(a):
    """Add past Claude and Codex conversations to the TSV as closed chats."""
    store.init()
    have = {r["sid"] for r in store.load()}
    skip = set() if a.all else store.forgotten()
    cutoff = time.time() - a.days * 86400
    seen_files, n, left = set(), {}, 0
    owner = {}  # session id -> account, from each login's own history file
    accounts = [x for x in store._accounts() if a.account in (None, x[0], x[2])]
    for acct, d, agent in accounts:
        try:
            with open(d / "history.jsonl", errors="replace") as fh:
                for line in fh:
                    try:
                        o = json.loads(line)
                        owner[o.get("sessionId") or o.get("session_id")] = acct
                    except ValueError:
                        pass
        except OSError:
            pass
    for acct, d, agent in accounts:
        found = (_codex_sessions(d) if agent == "codex" else
                 _claude_sessions(d) if agent == "claude" else [])
        for f, sid, cwd, title, mt in found:
            real = os.path.realpath(f)
            if real in seen_files or sid in have or mt < cutoff:
                continue
            seen_files.add(real)
            if sid in skip:
                left += 1
                continue
            who = owner.get(sid, acct)
            if store.agent_of(who) != agent:
                who = acct
            store.add(project=a.project or store.project_of(cwd or "~"),
                      account=who, kind=agent, title=title, tsrc="auto", cwd=cwd,
                      sid=sid, state="closed", created=str(int(mt)), updated=str(int(mt)))
            n[agent] = n.get(agent, 0) + 1
    print("imported " + (", ".join(f"{v} {k}" for k, v in n.items()) or "0")
          + f" conversations from the last {a.days} days (press H in the panel to see them)")
    if left:
        print(f"left out {left} you deleted in scl (scl import --all brings them back)")
    return 0


def cmd_kill(a):
    if mux.server_up():
        mux.tmux("kill-server")
    for r in store.load():
        if r["state"] == "open" and r["kind"] != "remote":
            store.update(r["id"], state="closed")
    return 0


# -- the remote side: what another machine's panel asks of this one ---------

def cmd_dump(a):
    """Print this machine's open chats and their state, one per line."""
    store.init()
    print(f"V\t1\t{remote.code_version()}")
    for n, agent in store.agents().items():
        print(f"A\t{n}\t{agent}")
    rows = [r for r in store.load() if r["state"] == "open" and r["kind"] != "remote"]
    up = mux.server_up()
    plist = mux.panes() if up else []
    bypane = {p["id"]: p for p in plist if p["id"]}
    live, now = [], time.time()
    for r in rows:
        p = bypane.get(r["id"])
        if p and p["dead"]:
            mux.close_chat(r["id"], plist)
        elif not p:
            if now - float(r["updated"] or 0) > 3:
                store.update(r["id"], state="closed")
        else:
            live.append((r, p))
    shots = mux.capture_many([p["pane"] for _, p in live])
    typed = mux.drafts(shots)
    for r, p in live:
        text = shots.get(p["pane"], "")
        st = store.get_status(r["id"])
        hooked = store.hooked(r["id"])
        cur, old, seen = st["status"], now - st["ts"], track.seen(text)
        if r["kind"] == "agy" and hooked:
            seen = cur if cur in ("working", "waiting") else None
        new, wait = None, 2 if hooked else 0.3
        if track.at_prompt(r, p):  # only a shell: nothing is running
            seen, text = None, ""
            new = "idle" if cur != "idle" else None
        elif seen == "working" and cur != "working" and old > wait:
            new = "working"
        elif seen == "waiting" and cur != "waiting" and old > wait:
            new = "waiting"
        elif seen is None and track.quiet_done(st, hooked, old):
            new = "done"
        if new:
            store.set_status(r["id"], new, "screen")
            st = store.get_status(r["id"])
        track.follow(r, p)
        print("\t".join(["S", r["id"], r["project"], r["account"], r["kind"],
                         store.clean(r["title"]), r["cwd"], st["status"],
                         f"{st['ts']:.6f}",
                         "1" if seen != "working" and track.limit(text) else "0",
                         track.agent_in(r, p) or "",  # agent typed into a terminal
                         "1" if p["pane"] in typed and r["kind"] in store.AGENTS else "0"]))
    if up:  # viewers whose ssh connection died
        fmt = "#{session_name}\t#{session_attached}\t#{session_created}"
        for line in mux.tmux("list-sessions", "-F", fmt).splitlines():
            n, att, made = (line.split("\t") + ["", "0"])[:3]
            if n.startswith("view-") and att == "0" and now - int(made or 0) > 15:
                mux.tmux("kill-session", "-t", f"={n}")
    return 0


def cmd_seen(a):
    """Persist visits on the machine that owns the chats, in one request."""
    visits = []
    for item in a.visits:
        rid, sep, value = item.partition(":")
        try:
            ts = float(value)
        except ValueError:
            ts = float("nan")
        if not sep or not remote.RID.fullmatch(rid) or not math.isfinite(ts) or ts < 0:
            sys.exit("scl seen: expected ID:TIMESTAMP")
        visits.append((rid, ts))
    for rid, ts in visits:
        store.mark_seen(rid, ts)
    return 0


def cmd_lsdir(a):
    """Folders inside a path, for the folder picker on another machine."""
    from . import popup
    p, dirs, ok = popup.lsdir(a.path)
    if p is None:
        return 1
    print(p)
    if not ok:
        print("! unreadable")
    for name, git in dirs:
        print(f"{'g' if git else '-'} {store.clean(name)}")
    return 0


def cmd_popup(a):
    from . import popup
    return popup.run(a)


def cmd_update(a):
    """Update this scl from git, then push the same code to every remote."""
    if (remote.ROOT / ".git").exists():
        r = subprocess.run(["git", "-C", str(remote.ROOT), "pull", "--ff-only"],
                           capture_output=True, text=True)
        print((r.stdout + r.stderr).strip().splitlines()[-1] if r.stdout + r.stderr
              else "git pull: no output")
    else:
        print("this copy is not a git checkout (it is updated from another machine)")
    for name in remote.remotes():
        rc, out, err = remote.install(name)
        print(f"{name}: {'updated' if not rc else 'failed: ' + (err or out.strip())}")
    print("restart scl (q, then scl) to run the new version here")
    return 0


def cmd_attach(a):
    """Show one chat full-screen in this terminal (used over ssh)."""
    mux.ensure_server()
    row = store.get(a.id)
    if not row:
        sys.exit(f"scl: no chat {a.id}")
    p = mux.pane_of(a.id)
    if not p or p["dead"]:
        if p:
            mux.close_chat(a.id)
        try:  # start it at the size of the terminal that will show it
            mux.pool_size("%dx%d" % os.get_terminal_size())
        except OSError:
            pass
        mux.spawn(row)
        p = mux.pane_of(a.id)
    if p["sess"].startswith("ui-"):  # a panel on this machine is showing it
        mux.release(p["win"])
        p = mux.pane_of(a.id)
    name = f"view-{os.getpid()}"
    idx = mux.tmux("new-session", "-d", "-s", name, "-P", "-F", "#{window_index}",
                   "sleep 86400", check=True)
    mux.tmux("link-window", "-k", "-s", p["win"], "-t", f"{name}:{idx}")
    mux.tmux("set-option", "-w", "-t", p["win"], "window-size", "latest")
    try:
        return subprocess.call(["tmux", "-u", "-L", mux.SOCK, "attach-session", "-t",
                                f"={name}"], env=mux.env())
    finally:
        mux.tmux("kill-session", "-t", f"={name}")


def cmd_close(a):
    if not remote.RID.match(a.id) or not store.get(a.id):
        sys.exit(f"scl: no chat {a.id}")
    mux.close_chat(a.id)
    return 0


def cmd_switch(a):
    err = mux.switch_account(a.id, a.account)
    if err:
        sys.exit(f"scl: {err}")
    return 0


def cmd_remote(a):
    """Manage other machines whose chats show up in the panel."""
    store.init()
    d = remote.remotes()
    if a.action == "add":
        if not a.name:
            sys.exit("usage: scl remote add NAME [SSH_TARGET]")
        target = a.target or a.name
        if not remote.NAME.match(a.name) or not remote.valid_target(target):
            sys.exit("scl: NAME may use letters, digits, . _ - and the ssh target "
                     "must not start with -")
        d[a.name] = target
        remote.save(d)
        print(f"installing scl on {d[a.name]} ...")
        rc, out, err = remote.install(a.name)
        if rc:
            sys.exit(f"scl: could not set up {a.name}: {err or out.strip()}")
        print(out.strip() or "ok: tmux, python3 and an agent found")
        rc, out, err = remote.run(a.name, ["accounts"])
        print(out.rstrip() if not rc else f"could not list accounts: {err}")
        print(f"\n{a.name} is connected. Its chats appear in the panel; "
              f"N then {a.name}:/some/dir starts one.")
    elif a.action == "rm":
        for r in store.load():
            if r["kind"] == "remote" and r["host"] == a.name:
                store.remove(r["id"])
        d.pop(a.name, None)
        remote.save(d)
    elif a.action == "unhide":
        for r in store.load():
            if r["kind"] == "remote" and r["host"] == a.name and r["state"] == "hidden":
                store.remove(r["id"])
    else:
        for n, t in d.items():
            rc, _, err = remote.run(n, ["dump"])
            print(f"{n:14}{t:30}{'ok' if not rc else 'unreachable: ' + err}")
        if not d:
            print("no remotes yet: scl remote add NAME [SSH_TARGET]")
    return 0


def cmd_attach_image(a):
    try:
        row = store.get(a.id)
        if not row:
            raise attachments.AttachmentError("Unknown chat ID")
        data = attachments.read_png(a.file) if a.file else None
        print(attachments.attach(row, data))
        return 0
    except (attachments.AttachmentError, OSError, RuntimeError) as e:
        print(f"scl: {e}", file=sys.stderr)
        return 1


def cmd_receive_image(a):
    try:
        attachments.target(a.id)
        data = sys.stdin.buffer.read(attachments.MAX_BYTES + 1)
        path = attachments.receive(a.id, data)
        print(json.dumps({"id": a.id, "path": path}))
        return 0
    except (attachments.AttachmentError, OSError, RuntimeError) as e:
        print(f"scl: {e}", file=sys.stderr)
        return 1


def cmd_read_file(a):
    from . import links
    try:
        links.send_file(a.id, a.path, sys.stdout.buffer)
        return 0
    except (links.LinkError, OSError, ValueError) as e:
        print(f"scl: {e}", file=sys.stderr)
        return 1


def cmd_open_link(a):
    from . import links
    return links.open_click(a)


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="scl", description="Side panel for many agent chats.")
    p.add_argument("-p", "--project", help="show one project (. = this directory's)")
    p.add_argument("-a", "--account", help="account for new chats")
    p.add_argument("--open", help=argparse.SUPPRESS)
    p.add_argument("--no-attach", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(fn=cmd_ui, dir=None)
    sub = p.add_subparsers(metavar="command")

    s = sub.add_parser("ls", help="list chats")
    s.add_argument("-p", "--project")
    s.add_argument("-a", "--all", action="store_true", help="include closed chats")
    s.set_defaults(fn=cmd_ls)
    s = sub.add_parser("resume", help="list closed chats, or reopen one by id")
    s.add_argument("id", nargs="?")
    s.add_argument("-p", "--project")
    s.set_defaults(fn=cmd_resume)
    s = sub.add_parser("new", help="start a chat in the background")
    s.add_argument("-p", "--project")
    s.add_argument("-a", "--account")
    s.add_argument("-d", "--dir")
    s.add_argument("-t", "--title")
    s.add_argument("--flags", help="extra agent flags, as --flags='...'")
    s.add_argument("--shell", action="store_true")
    s.add_argument("--ssh", metavar="HOST")
    s.add_argument("--size", metavar="WxH", help="start it at this size")
    s.set_defaults(fn=cmd_new)
    s = sub.add_parser("claude", help="in a terminal tab: start a tracked Claude chat")
    s.add_argument("-a", "--account")
    s.add_argument("args", nargs=argparse.REMAINDER, help="passed on to claude")
    s.set_defaults(fn=cmd_claude)
    s = sub.add_parser("accounts", help="list accounts | add: accounts NAME [DIR "
                       "[claude|codex|agy]] | accounts rm NAME")
    s.add_argument("name", nargs="?")
    s.add_argument("config_dir", nargs="?")
    s.add_argument("agent", nargs="?")
    s.set_defaults(fn=cmd_accounts)
    s = sub.add_parser("deepseek", help="add an account that runs Claude Code on "
                       "DeepSeek (asks for the API key)")
    s.add_argument("name", nargs="?", default="deepseek")
    s.add_argument("dir", nargs="?", help="Claude config folder, default ~/.claude-deepseek")
    s.set_defaults(fn=cmd_deepseek)
    sub.add_parser("codex", help="in a terminal tab: start a tracked Codex chat")
    sub.add_parser("agy", help="in a terminal tab: start a tracked Antigravity chat")
    sub.add_parser("shell-init", help="for your shell's rc file: tracks claude, codex and agy")
    sub.add_parser("presets", help="named flags, one name for every agent: "
                   "presets NAME claude=... codex=... (presets -h)")
    s = sub.add_parser("import", help="add past Claude and Codex conversations as "
                       "closed chats")
    s.add_argument("-p", "--project")
    s.add_argument("-a", "--account", help="only this account, or agent (claude, codex)")
    s.add_argument("--all", action="store_true",
                   help="also the ones you deleted in scl")
    s.add_argument("--days", type=int, default=14)
    s.set_defaults(fn=cmd_import)
    s = sub.add_parser("kill-server", help="stop every chat and the scl server")
    s.set_defaults(fn=cmd_kill)
    s = sub.add_parser("remote", help="other machines: add NAME [SSH_TARGET] | ls | "
                       "rm NAME | unhide NAME")
    s.add_argument("action", nargs="?", default="ls",
                   choices=["add", "ls", "rm", "unhide"])
    s.add_argument("name", nargs="?")
    s.add_argument("target", nargs="?")
    s.set_defaults(fn=cmd_remote)
    s = sub.add_parser("update", help="update scl here (git pull) and on every remote")
    s.set_defaults(fn=cmd_update)
    s = sub.add_parser("lsdir")
    s.add_argument("path")
    s.set_defaults(fn=cmd_lsdir)
    s = sub.add_parser("_popup")
    for x in ("kind", "title", "hint", "initial", "items", "host", "border", "out"):
        s.add_argument("--" + x, default="")
    s.add_argument("--items-file", default="")
    s.set_defaults(fn=cmd_popup)
    s = sub.add_parser("dump")
    s.set_defaults(fn=cmd_dump)
    s = sub.add_parser("seen", help="acknowledge viewed completions on this machine")
    s.add_argument("visits", nargs="+", metavar="ID:TIMESTAMP")
    s.set_defaults(fn=cmd_seen)
    s = sub.add_parser("attach-image", help="paste a clipboard image path into a chat without sending")
    s.add_argument("id")
    s.add_argument("--file", metavar="PNG", help="use a saved PNG instead of the clipboard")
    s.set_defaults(fn=cmd_attach_image)
    s = sub.add_parser("_receive-image")
    s.add_argument("id")
    s.set_defaults(fn=cmd_receive_image)
    s = sub.add_parser("_read-file")
    s.add_argument("id")
    s.add_argument("path")
    s.set_defaults(fn=cmd_read_file)
    s = sub.add_parser("_open-link")
    for name in ("pane", "client", "word", "line", "hyperlink"):
        s.add_argument("--" + name, default="")
    s.add_argument("--x", type=int, default=0)
    s.add_argument("--left", type=int, default=0)
    s.set_defaults(fn=cmd_open_link)
    for name, fn, extra in (("attach", cmd_attach, ()), ("close", cmd_close, ()),
                            ("switch", cmd_switch, ("account",))):
        s = sub.add_parser(name)
        s.add_argument("id")
        for x in extra:
            s.add_argument(x)
        s.set_defaults(fn=fn)
    s = sub.add_parser("hook")
    s.set_defaults(fn=cmd_hook)
    s = sub.add_parser("_agy-status")
    s.set_defaults(fn=cmd_agy_status)
    s = sub.add_parser("_blank")
    s.set_defaults(fn=cmd_blank)
    s = sub.add_parser("_sidebar")
    s.add_argument("--project", default="")
    s.add_argument("--account", default="")
    s.add_argument("--open", default="")
    s.set_defaults(fn=cmd_sidebar)
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["_exec"]:
        return cmd_exec(argv[1:])
    if argv[:1] == ["presets"]:
        return cmd_presets(argv[1:])  # flags after the name are not ours to parse
    if argv and argv[0] in store.AGENTS:
        # everything after `scl claude` (except -a ACCOUNT) belongs to the agent
        rest, account = argv[1:], None
        if rest[:1] in (["-a"], ["--account"]) and len(rest) > 1:
            account, rest = rest[1], rest[2:]
        typed = rest[:1] == ["--typed"]
        if typed or rest[:1] == ["--"]:
            rest = rest[1:]
        return cmd_claude(argparse.Namespace(
            account=account, args=rest, typed=typed,
            agent=None if account else argv[0])) or 0
    if argv[:1] == ["shell-init"]:
        print(SHELL_INIT.format(scl=shlex.quote(mux.SCL_BIN)), end="")
        return 0
    a = p.parse_args(argv)
    return a.fn(a) or 0
