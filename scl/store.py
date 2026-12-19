"""On-disk state: the sessions TSV, accounts, per-session status files, config."""
import fcntl
import os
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
DEFAULTS = {"leader": "C-w", "claude_cmd": "claude", "sidebar_width": "34",
            "auto_update": "on", "ask_flags": "on"}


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
        ACCOUNTS.write_text("# name\tconfig_dir   (one Claude login per line)\n"
                            + "\n".join(rows) + "\n")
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


def accounts():
    """Ordered {name: config_dir Path}."""
    out = {}
    try:
        for line in ACCOUNTS.read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                p = line.split("\t") if "\t" in line else line.split()
                if len(p) >= 2:
                    out[p[0].strip()] = Path(p[1].strip()).expanduser()
    except OSError:
        pass
    return out or {"claude1": DEFAULT_DIR}


def add_account(name, directory):
    init()
    acc = accounts()
    acc[name] = Path(directory).expanduser()
    ACCOUNTS.write_text("# name\tconfig_dir   (one Claude login per line)\n"
                        + "".join(f"{n}\t{d}\n" for n, d in acc.items()))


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


def set_state(key, value):
    lines = []
    try:
        lines = [l for l in (HOME / "state").read_text().splitlines()
                 if not l.startswith(key + "=")]
    except OSError:
        pass
    (HOME / "state").write_text("\n".join(lines + [f"{key}={clean(value)}"]) + "\n")


def default_account():
    accs = list(accounts())
    a = state("account")
    return a if a in accs else accs[0]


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
        row.setdefault("state", "open")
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
    try:
        (STATUS / id_).unlink()
    except OSError:
        pass


# -- live status: one tiny file per session -------------------------------
# statuses: idle | working | waiting (agent asked something) | done (finished,
# not looked at yet)

def set_status(id_, status, src="hook", msg=""):
    STATUS.mkdir(parents=True, exist_ok=True)
    tmp = STATUS / f".{id_}.{os.getpid()}"
    tmp.write_text(f"{status}\t{time.time():.2f}\t{src}\t{clean(msg)[:200]}")
    os.replace(tmp, STATUS / id_)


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
