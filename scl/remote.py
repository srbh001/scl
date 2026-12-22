"""Chats on other machines.

Each machine runs its own scl: its own tmux server, Claude logins, hooks and
sessions.tsv. Image attachments are explicitly uploaded to the owning machine.
The local panel asks a remote for its list (`scl dump`), sends it commands
(`scl new`, `switch`,
`close`) and attaches to a chat's screen (`scl attach`), all over ssh.
"""
import os
import re
import shlex
import subprocess
from pathlib import Path

from . import store

FILE = store.HOME / "remotes.tsv"
SSH = os.environ.get("SCL_SSH", "ssh")
RSCL = 'PATH="$HOME/.local/bin:$PATH" scl'
ROOT = Path(__file__).resolve().parent.parent


RID = re.compile(r"^[0-9a-f]{6}$")          # a chat id, as store.add makes them
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
STATUSES = ("idle", "working", "waiting", "done")


def valid_target(t):
    """An ssh destination, not something ssh would read as an option."""
    return bool(t) and not t.startswith("-") and not re.search(r"[\s\x00-\x1f]", t)


def remotes():
    """{name: ssh target}"""
    out = {}
    try:
        for line in FILE.read_text().splitlines():
            p = line.split("\t")
            if (len(p) >= 2 and not line.startswith("#") and NAME.match(p[0])
                    and valid_target(p[1])):
                out[p[0]] = p[1]
    except OSError:
        pass
    return out


def save(d):
    store.init()
    FILE.write_text("# name\tssh target\n" + "".join(f"{n}\t{t}\n" for n, t in d.items()))


def opts():
    # one shared connection per host, so each request is quick
    return ["-o", "ControlMaster=auto", "-o", f"ControlPath={store.HOME}/cm-%C",
            "-o", "ControlPersist=300", "-o", "ConnectTimeout=8"]


def sh(name, script, timeout=15, data=None):
    """Run a shell snippet on the remote. (returncode, stdout, last stderr line)"""
    target = remotes().get(name)
    if not target:
        return 1, "", f"no remote {name}"
    try:
        r = subprocess.run([SSH, *opts(), "-o", "BatchMode=yes", "--", target, script],
                           capture_output=True, input=data, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    err = r.stderr.decode(errors="replace").strip().splitlines()
    return r.returncode, r.stdout.decode(errors="replace"), err[-1] if err else ""


def run(name, args, timeout=15):
    """Run `scl <args>` on the remote."""
    return sh(name, f"{RSCL} {shlex.join(args)}", timeout)


def attach_cmd(name, rid):
    target = remotes().get(name)
    if not target or not RID.match(rid):
        return "echo 'scl: unknown remote or chat'; sleep 5"
    return shlex.join([SSH, "-t", *opts(), "--", target, f"{RSCL} attach {rid}"])


def code_version():
    """Fingerprint of this scl's code, to tell when a remote has another one."""
    import hashlib
    h = hashlib.sha1()
    for f in [ROOT / "bin" / "scl", *sorted((ROOT / "scl").glob("*.py"))]:
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def install(name):
    """Copy this scl to the remote and report what it is missing."""
    tar = subprocess.run(["tar", "czf", "-", "--exclude", "__pycache__", "-C",
                          str(ROOT), "bin", "scl"], capture_output=True,
                         env={**os.environ, "COPYFILE_DISABLE": "1"}).stdout  # no macOS ._ files
    # Modules this copy no longer has must go too: code_version() hashes
    # every scl/*.py, so a leftover one keeps the remote "out of date".
    ours = " ".join(sorted(f.name for f in (ROOT / "scl").glob("*.py")))
    prune = (f'for f in ~/.scl-src/scl/*.py; do case " {ours} " in '
             '*" ${f##*/} "*) ;; *) rm -f "$f" ;; esac; done; ')
    return sh(name, "mkdir -p ~/.scl-src ~/.local/bin && tar xzf - -C ~/.scl-src && " + prune +
              "ln -sf ~/.scl-src/bin/scl ~/.local/bin/scl && "
              'PATH="$HOME/.local/bin:$PATH"; for c in tmux python3; do '
              'command -v $c >/dev/null || echo "missing: $c"; done; '
              'if ! command -v claude >/dev/null && ! command -v codex >/dev/null '
              '&& ! command -v agy >/dev/null; then echo "missing: agent (claude, codex or agy)"; fi',
              60, tar)
