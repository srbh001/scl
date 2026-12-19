"""Chats on other machines.

Each machine runs its own scl: its own tmux server, Claude logins, hooks and
sessions.tsv. Nothing is copied between machines. The local panel only asks a
remote for its list (`scl dump`), sends it commands (`scl new`, `switch`,
`close`) and attaches to a chat's screen (`scl attach`), all over ssh.
"""
import os
import shlex
import subprocess
from pathlib import Path

from . import store

FILE = store.HOME / "remotes.tsv"
SSH = os.environ.get("SCL_SSH", "ssh")
RSCL = 'PATH="$HOME/.local/bin:$PATH" scl'
ROOT = Path(__file__).resolve().parent.parent


def remotes():
    """{name: ssh target}"""
    out = {}
    try:
        for line in FILE.read_text().splitlines():
            p = line.split("\t")
            if len(p) >= 2 and not line.startswith("#"):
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
        r = subprocess.run([SSH, *opts(), "-o", "BatchMode=yes", target, script],
                           capture_output=True, input=data, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    err = r.stderr.decode(errors="replace").strip().splitlines()
    return r.returncode, r.stdout.decode(errors="replace"), err[-1] if err else ""


def run(name, args, timeout=15):
    """Run `scl <args>` on the remote."""
    return sh(name, f"{RSCL} {shlex.join(args)}", timeout)


def attach_cmd(name, rid):
    target = remotes().get(name, name)
    return shlex.join([SSH, "-t", *opts(), target, f"{RSCL} attach {rid}"])


def install(name):
    """Copy this scl to the remote and report what it is missing."""
    tar = subprocess.run(["tar", "czf", "-", "--exclude", "__pycache__", "-C",
                          str(ROOT), "bin", "scl"], capture_output=True).stdout
    return sh(name, "mkdir -p ~/.scl-src ~/.local/bin && tar xzf - -C ~/.scl-src && "
              "ln -sf ~/.scl-src/bin/scl ~/.local/bin/scl && "
              'PATH="$HOME/.local/bin:$PATH"; for c in tmux python3 claude; do '
              'command -v $c >/dev/null || echo "missing: $c"; done', 60, tar)
