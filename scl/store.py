"""On-disk state: the sessions TSV, accounts, per-session status files, config."""
import fcntl
import math
import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

HOME = Path(os.environ.get("SCL_HOME", "~/.scl")).expanduser()
SESSIONS = HOME / "sessions.tsv"
ACCOUNTS = HOME / "accounts.tsv"
CONFIG = HOME / "config"
STATUS = HOME / "status"
HOOKS = HOME / "hooks-settings.json"
TMUX_CONF = HOME / "tmux.conf"
LOG = HOME / "scl.log"
DEFAULT_DIR = Path("~/.claude").expanduser()

# One row per chat. `tsrc` says where the title came from: auto (placeholder),
# prompt (first message), agent (Claude named it), user (renamed by hand).
FIELDS = ["id", "project", "account", "kind", "title", "tsrc", "cwd", "host",
          "sid", "created", "updated", "state", "flags"]
DEFAULTS = {"leader": "C-w", "claude_cmd": "claude", "codex_cmd": "codex", "agy_cmd": "agy",
            "sidebar_width": "34", "auto_update": "on", "ask_flags": "on"}
# The agents a chat can run. A row's `kind` is one of these, or shell / ssh /
# remote. Each account/profile belongs to one agent.
AGENTS = ("claude", "codex", "agy")
AGENT_DIR = {"claude": "~/.claude", "codex": "~/.codex",
             "agy": "~/.gemini/antigravity-cli"}
PRESETS = HOME / "presets.tsv"
ENV = HOME / "env"
ACCOUNTS_HEAD = ("# name\tconfig_dir\tagent   (one login per line; agent is claude "
                 "or codex or agy, claude if left out)\n")
PRESETS_HEAD = ("# name\twhere\tflags   (named flags, offered when a chat starts. `where` is "
                "an agent, claude/codex/agy, or one account's name; an account's line wins)\n")
FORGOTTEN = HOME / "forgotten"
PRESETS_SEED = [("yolo", "claude", "--dangerously-skip-permissions"),
                ("plan", "claude", "--permission-mode plan"),
                ("yolo", "codex", "--dangerously-bypass-approvals-and-sandbox"),
                ("yolo", "agy", "--dangerously-skip-permissions"),
                ("plan", "agy", "--mode plan")]


def private():
    """Only the owner may read or change scl's files.

    They hold the hook command Claude runs, the tmux config, chat titles and
    ssh connection sockets, so a writable folder would let someone else run
    commands as this user.
    """
    HOME.mkdir(parents=True, exist_ok=True)
    try:
        if HOME.stat().st_mode & 0o077:
            os.chmod(HOME, 0o700)
    except OSError:
        pass


def init():
    private()
    STATUS.mkdir(parents=True, exist_ok=True)
    if not ACCOUNTS.exists():
        rows = []
        for n, d in (("claude1", "~/.claude"), ("claude2", "~/.claude2"),
                     ("claude3", "~/.claude3")):
            if Path(d).expanduser().is_dir():
                rows.append(f"{n}\t{d}")
        if not rows:
            rows = ["claude1\t~/.claude"]
        ACCOUNTS.write_text(ACCOUNTS_HEAD + "\n".join(rows) + "\n")
    if not state("codex_seen") and (Path(AGENT_DIR["codex"]).expanduser()
                                    / "auth.json").exists():
        # once: a Codex login on this machine becomes an account
        set_state("codex_seen", "1")
        if "codex" not in agents().values():
            name = "codex" if "codex" not in accounts() else "codex1"
            add_account(name, AGENT_DIR["codex"], "codex")
    if not state("agy_seen") and (shutil.which("agy") or Path(AGENT_DIR["agy"]).expanduser().is_dir()):
        set_state("agy_seen", "1")
        if "agy" not in agents().values():
            name = "agy"
            while name in accounts():
                name += "1"
            add_account(name, AGENT_DIR["agy"], "agy")
    if not PRESETS.exists():
        PRESETS.write_text(PRESETS_HEAD + "".join(
            f"{n}\t{a}\t{f}\n" for n, a, f in PRESETS_SEED))
    if not state("agy_presets"):
        existing = {(n, a) for n, a, _ in _presets()}
        for n, a, f in PRESETS_SEED:
            if a == "agy" and (n, a) not in existing:
                set_preset(n, a, f)
        set_state("agy_presets", "1")
    if not CONFIG.exists():
        CONFIG.write_text("# scl settings, key=value\n"
                          + "".join(f"# {k}={v}\n" for k, v in DEFAULTS.items()))


def config():
    cfg = dict(DEFAULTS)
    try:
        for line in CONFIG.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip()
    except OSError:
        pass
    return cfg


def _accounts():
    """[(name, config_dir Path, agent)] in file order."""
    out = []
    try:
        for line in ACCOUNTS.read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                p = line.split("\t") if "\t" in line else line.split()
                if len(p) >= 2:
                    agent = p[2].strip() if len(p) > 2 else ""
                    out.append((p[0].strip(), Path(p[1].strip()).expanduser(),
                                agent if agent in AGENTS else "claude"))
    except OSError:
        pass
    return out or [("claude1", DEFAULT_DIR, "claude")]


def accounts():
    """Ordered {name: config_dir Path}."""
    return {n: d for n, d, _ in _accounts()}


def agents():
    """{account name: agent}"""
    return {n: a for n, _, a in _accounts()}


def agent_of(account):
    return agents().get(account, "claude")


def add_account(name, directory, agent="claude"):
    private()
    rows = [r for r in _accounts() if r[0] != name] if ACCOUNTS.exists() else []
    rows.append((name, Path(directory).expanduser(), agent))
    _save_accounts(rows)


def _save_accounts(rows):
    home = str(Path.home())
    ACCOUNTS.write_text(ACCOUNTS_HEAD + "".join(
        f"{n}\t{'~' + str(d)[len(home):] if str(d).startswith(home) else d}\t{a}\n"
        for n, d, a in rows))


def remove_account(name):
    rows = [r for r in _accounts() if r[0] != name]
    _save_accounts(rows)
    try:
        env_file(name).unlink()
    except OSError:
        pass


def env_file(account):
    """Extra environment for one account (an API key, a base URL, a model):
    KEY=VALUE lines. This is how a Claude account points at another provider."""
    return ENV / account


def account_env(account):
    out = {}
    try:
        for line in env_file(account).read_text().splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[7:].lstrip()
            k, eq, v = line.partition("=")
            if eq and k and not k.startswith("#") and k.replace("_", "a").isalnum():
                if len(v) > 1 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                out[k] = v
    except OSError:
        pass
    return out


def set_account_env(account, env):
    private()
    ENV.mkdir(mode=0o700, exist_ok=True)
    f = env_file(account)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("".join(f"{k}={v}\n" for k, v in env.items()))
    os.chmod(f, 0o600)


# -- named flag presets ------------------------------------------------------
# One name, e.g. yolo, can mean different flags for each agent, and again for
# one account (a DeepSeek account is Claude Code, but may want its own).

def _presets():
    """[(name, where, flags)] in file order; where = agent or account name."""
    out = []
    try:
        for line in PRESETS.read_text().splitlines():
            p = line.split("\t")
            if len(p) >= 3 and not line.startswith("#") and p[0] and p[1]:
                out.append((p[0].strip(), p[1].strip(), p[2].strip()))
    except OSError:
        pass
    return out


def presets(account, agent=None):
    """What each preset name means for this account, as an ordered
    [(name, flags, for_all)]. `for_all` names work with every agent and come
    first. `agent` can supply a remote account's agent without consulting
    this machine's accounts."""
    agent, rows = agent or agent_of(account), _presets()
    mine, has = {}, {}
    for n, where, f in rows:
        if where in AGENTS:
            has.setdefault(n, set()).add(where)
            if where == agent:
                mine.setdefault(n, f)
    for n, where, f in rows:
        if where == account and where not in AGENTS:
            mine[n] = f
    out = [(n, f, has.get(n, set()) >= set(AGENTS)) for n, f in mine.items()]
    return sorted(out, key=lambda x: not x[2])


def set_preset(name, where, flags):
    """Save what a preset means for an agent or account; empty removes it."""
    private()
    rows = [r for r in _presets() if (r[0], r[1]) != (name, where)]
    if flags:
        rows.append((clean(name), clean(where), clean(flags)))
    order = []
    for r in rows:  # keep one name's lines together
        if r[0] not in order:
            order.append(r[0])
    rows.sort(key=lambda r: order.index(r[0]))
    PRESETS.write_text(PRESETS_HEAD + "".join(f"{n}\t{a}\t{f}\n" for n, a, f in rows))


def expand_flags(text, account):
    """Turn leading @names into what they mean for this account. (flags, error)"""
    words = (text or "").split()
    known = {n: f for n, f, _ in presets(account)}
    out = []
    while words and words[0].startswith("@"):
        name = words.pop(0)[1:]
        if name not in known:
            return "", f"no preset @{name} for {account} (see: scl presets)"
        out.append(known[name])
    return " ".join(out + words), ""


def recent_flags(agent, add=None):
    """Flags typed by hand lately, newest first; `add` puts one on top."""
    old = [x for x in state(f"recent_{agent}").split("\t") if x]
    if add:
        old = ([clean(add)] + [x for x in old if x != clean(add)])[:5]
        set_state(f"recent_{agent}", "\t".join(old), raw=True)
    return old


def forget(sid):
    """Remember that a conversation was deleted here, so import skips it."""
    if sid:
        with open(FORGOTTEN, "a") as f:
            f.write(clean(sid) + "\n")


def forgotten():
    try:
        return set(FORGOTTEN.read_text().split())
    except OSError:
        return set()


def project_of(cwd):
    """Project name for a directory: the git repo it is in, else the folder."""
    p = Path(cwd).expanduser().resolve()
    for d in (p, *p.parents):
        if (d / ".git").exists():
            return d.name
    return "home" if p == Path.home() else (p.name or "root")


def state(key, default=""):
    """Small remembered choices, e.g. the account new chats use."""
    try:
        for line in (HOME / "state").read_text().splitlines():
            k, _, v = line.partition("=")
            if k == key:
                return v
    except OSError:
        pass
    return default


def set_state(key, value, raw=False):
    lines = []
    try:
        lines = [l for l in (HOME / "state").read_text().splitlines()
                 if not l.startswith(key + "=")]
    except OSError:
        pass
    value = value.replace("\n", " ") if raw else clean(value)
    (HOME / "state").write_text("\n".join(lines + [f"{key}={value}"]) + "\n")


def default_account(agent=None):
    """The account new chats use; with `agent`, the first one of that agent
    unless the remembered account already is one."""
    rows = [(n, a) for n, _, a in _accounts() if agent in (None, a)]
    if not rows:
        return ""
    a = state("account")
    return a if a in [n for n, _ in rows] else rows[0][0]


def clean(v):
    """One TSV cell: no tabs, newlines or terminal control characters."""
    return "".join(" " if c in "\t\n\r" else c for c in str(v)
                   if c in "\t\n\r" or (c >= " " and not "\x7f" <= c <= "\x9f")).strip()


@contextmanager
def _lock():
    private()
    with open(HOME / ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _read():
    rows = []
    try:
        lines = SESSIONS.read_text().splitlines()
    except OSError:
        return rows
    for line in lines[1:]:
        if line:
            p = line.split("\t")
            rows.append(dict(zip(FIELDS, p + [""] * (len(FIELDS) - len(p)))))
    return rows


def _write(rows):
    tmp = SESSIONS.with_suffix(".tmp")
    tmp.write_text("\t".join(FIELDS) + "\n" + "".join(
        "\t".join(clean(r.get(f, "")) for f in FIELDS) + "\n" for r in rows))
    os.replace(tmp, SESSIONS)


def load():
    return _read()


def mtime():
    try:
        return SESSIONS.stat().st_mtime_ns
    except OSError:
        return 0


def get(sid_):
    for r in _read():
        if r["id"] == sid_:
            return r
    return None


def now():
    return str(int(time.time()))


def add(**kw):
    with _lock():
        rows = _read()
        ids = {r["id"] for r in rows}
        import secrets
        while True:
            new = secrets.token_hex(3)
            if new not in ids:
                break
        row = {f: "" for f in FIELDS}
        row.update(kw)
        row.update(id=new, created=row["created"] or now(),
                   updated=row["updated"] or now())
        row["state"] = row["state"] or "open"
        rows.append(row)
        _write(rows)
    return row


def update(id_, **kw):
    """Change fields of one row. Returns the new row or None."""
    with _lock():
        rows = _read()
        for r in rows:
            if r["id"] == id_:
                if all(r.get(k) == clean(v) for k, v in kw.items()):
                    return r
                r.update({k: clean(v) for k, v in kw.items()})
                r["updated"] = now()
                _write(rows)
                return r
    return None


def remove(id_):
    with _lock():
        _write([r for r in _read() if r["id"] != id_])
    for f in (STATUS / id_, STATUS / f"{id_}.hooked", STATUS / f"{id_}.pending"):
        try:
            f.unlink()
        except OSError:
            pass


def hooked(id_, on=None):
    """Whether this chat's agent reports through hooks. Then its own word
    counts for "asking", not what the screen looks like."""
    f = STATUS / f"{id_}.hooked"
    if on is None:
        return f.exists()
    try:
        if on:
            STATUS.mkdir(parents=True, exist_ok=True)
            f.touch()
        else:
            f.unlink()
    except OSError:
        pass


# -- live status: one tiny file per session -------------------------------
# statuses: idle | working | waiting (agent asked something) | done (finished,
# not looked at yet)

@contextmanager
def _status_lock():
    # Hooks, panels and remote acknowledgements can write at the same time.
    STATUS.mkdir(parents=True, exist_ok=True)
    with open(STATUS / ".lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _write_status(id_, status, ts, src, msg):
    tmp = STATUS / f".{id_}.{os.getpid()}"
    tmp.write_text(f"{status}\t{ts:.6f}\t{src}\t{clean(msg)[:200]}")
    os.replace(tmp, STATUS / id_)


def set_status(id_, status, src="hook", msg="", ts=None):
    with _status_lock():
        if ts is None:
            # Each event needs its own timestamp, even within one clock tick.
            ts = max(time.time(), get_status(id_)["ts"] + 0.000001)
        _write_status(id_, status, ts, src, msg)


def mark_seen(id_, ts, pending=False):
    """Acknowledge only the completion actually viewed, never a newer event.

    Remote proxies also keep a durable outgoing receipt so quitting the panel
    or a lost connection cannot forget the visit before the owner receives it.
    """
    with _status_lock():
        st = get_status(id_)
        if st["status"] != "done" or st["ts"] != ts:
            return False
        if pending:
            tmp = STATUS / f".{id_}.pending.{os.getpid()}"
            tmp.write_text(f"{ts:.6f}")
            os.replace(tmp, STATUS / f"{id_}.pending")
        _write_status(id_, "idle", ts, "seen", "")
        return True


def report_state(id_, status, src):
    """Observe a full agent state without re-notifying on repeated idle reports."""
    with _status_lock():
        st = get_status(id_)
        if status == "idle":
            if st["status"] not in ("working", "waiting"):
                return
            status = "done"
        if status != st["status"]:
            ts = max(time.time(), st["ts"] + 0.000001)
            _write_status(id_, status, ts, src, "")


def pending_seen(id_):
    try:
        ts = float((STATUS / f"{id_}.pending").read_text())
        return ts if math.isfinite(ts) and ts >= 0 else None
    except (OSError, ValueError):
        return None


def clear_pending_seen(id_, ts):
    with _status_lock():
        if pending_seen(id_) == ts:
            (STATUS / f"{id_}.pending").unlink()


def get_status(id_):
    try:
        p = (STATUS / id_).read_text().split("\t")
        return {"status": p[0], "ts": float(p[1]), "src": p[2],
                "msg": p[3] if len(p) > 3 else ""}
    except (OSError, ValueError, IndexError):
        return {"status": "idle", "ts": 0.0, "src": "", "msg": ""}


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write(time.strftime("%F %T ") + msg.rstrip() + "\n")
    except OSError:
        pass
