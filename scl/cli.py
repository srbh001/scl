"""Command line entry points."""
import argparse
import glob
import json
import os
import shlex
import signal
import sys
import time

from . import mux, store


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
    text = ["no chat open", "", "n      new Claude chat", "enter  open the selected chat",
            "?      all keys", "", f"{lead} w   jump between panel and chat"]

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


def cmd_claude(a):
    """Inside a terminal tab: run Claude here as a tracked chat."""
    import subprocess
    import uuid
    id_ = os.environ.get("SCL_ID")
    row = store.get(id_) if id_ else None
    if not row or not sys.stdin.isatty():
        sys.exit("scl claude: run this at the prompt of an scl terminal tab")
    accs = store.accounts()
    acct = a.account or store.default_account()
    if acct not in accs:
        sys.exit(f"scl: unknown account {acct}")
    cwd = os.getcwd()
    row = store.update(id_, kind="claude", account=acct, cwd=cwd,
                       project=store.project_of(cwd), title="new chat",
                       tsrc="auto", sid=str(uuid.uuid4()))
    store.set_status(id_, "idle", "scl")
    own = not any(x in a.args for x in ("-r", "--resume", "-c", "--continue"))
    cmd = shlex.split(mux.claude_cmd(row, False, session=own)) + a.args
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        rc = subprocess.call(cmd)
    finally:
        # back to a terminal tab; keep the conversation as a closed chat
        row = store.get(id_) or row
        if mux.transcript(acct, row["sid"]) and row["title"] != "new chat":
            store.add(project=row["project"], account=acct, kind="claude",
                      title=row["title"], tsrc=row["tsrc"], cwd=cwd,
                      sid=row["sid"], state="closed")
        store.update(id_, kind="shell", account="-", tsrc="auto", sid="",
                     title=f"term {os.path.basename(cwd) or '/'}")
        store.set_status(id_, "idle", "scl")
    return rc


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
    r = mux.new_chat(a.project, acct,
                     os.path.abspath(a.dir or os.getcwd()), kind, a.ssh or "",
                     a.title or "")
    print(r["id"])
    return 0


def cmd_accounts(a):
    store.init()
    if a.name:
        if not a.config_dir:
            sys.exit("usage: scl accounts <name> <config_dir>")
        store.add_account(a.name, a.config_dir)
    for n, d in store.accounts().items():
        login = ""
        for f in (d / ".claude.json", d.parent / ".claude.json"):
            try:
                login = json.loads(f.read_text()).get("oauthAccount", {}).get(
                    "emailAddress", "")
                break
            except (OSError, ValueError):
                continue
        print(f"{n:10}{str(d):28}{login or 'not logged in?'}")
    return 0


def cmd_import(a):
    """Add past Claude conversations to the TSV as closed chats."""
    store.init()
    have = {r["sid"] for r in store.load()}
    cutoff = time.time() - a.days * 86400
    seen_files, n = set(), 0
    owner = {}  # session id -> account, from each login's own history file
    for acct, d in store.accounts().items():
        try:
            with open(d / "history.jsonl", errors="replace") as fh:
                for line in fh:
                    try:
                        owner[json.loads(line).get("sessionId")] = acct
                    except ValueError:
                        pass
        except OSError:
            pass
    for acct, d in store.accounts().items():
        for f in glob.glob(str(d / "projects" / "*" / "*.jsonl")):
            real = os.path.realpath(f)
            sid = os.path.basename(f)[:-6]
            mt = os.path.getmtime(f)
            if real in seen_files or sid in have or mt < cutoff:
                continue
            seen_files.add(real)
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
            if not title:
                continue
            store.add(project=a.project or store.project_of(cwd or "~"),
                      account=owner.get(sid, acct), kind="claude",
                      title=title, tsrc="auto", cwd=cwd, sid=sid, state="closed",
                      created=str(int(mt)), updated=str(int(mt)))
            n += 1
    print(f"imported {n} conversations (press H in the panel to see them)")
    return 0


def cmd_kill(a):
    if mux.server_up():
        mux.tmux("kill-server")
    for r in store.load():
        if r["state"] == "open":
            store.update(r["id"], state="closed")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="scl", description="Side panel for many agent chats.")
    p.add_argument("-p", "--project", help="show one project (. = this directory's)")
    p.add_argument("-a", "--account", help="Claude account for new chats")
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
    s.add_argument("--shell", action="store_true")
    s.add_argument("--ssh", metavar="HOST")
    s.set_defaults(fn=cmd_new)
    s = sub.add_parser("claude", help="in a terminal tab: start a tracked Claude chat")
    s.add_argument("-a", "--account")
    s.add_argument("args", nargs=argparse.REMAINDER, help="passed on to claude")
    s.set_defaults(fn=cmd_claude)
    s = sub.add_parser("accounts", help="list accounts, or add: accounts NAME DIR")
    s.add_argument("name", nargs="?")
    s.add_argument("config_dir", nargs="?")
    s.set_defaults(fn=cmd_accounts)
    s = sub.add_parser("import", help="add past Claude conversations as closed chats")
    s.add_argument("-p", "--project")
    s.add_argument("--days", type=int, default=14)
    s.set_defaults(fn=cmd_import)
    s = sub.add_parser("kill-server", help="stop every chat and the scl server")
    s.set_defaults(fn=cmd_kill)
    s = sub.add_parser("hook")
    s.set_defaults(fn=cmd_hook)
    s = sub.add_parser("_blank")
    s.set_defaults(fn=cmd_blank)
    s = sub.add_parser("_sidebar")
    s.add_argument("--project", default="")
    s.add_argument("--account", default="")
    s.add_argument("--open", default="")
    s.set_defaults(fn=cmd_sidebar)
    a = p.parse_args(argv)
    return a.fn(a) or 0
