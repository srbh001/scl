"""The left panel: list of chats, status bullets, keys."""
import curses
import json
import locale
import math
import os
import queue
import re
import shlex
import time

import threading

from . import attachments, mux, navigation, popup, remote, render, store, theme, track

SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
HELP = """\
Chats
  ctrl-click  open link; download PDF/image
  j k / ↑ ↓   move (wheel too)
  enter       open the chat and go to it
  space       open it, stay in the panel
  1-9         open the nth chat
  click       open a chat
New
  n           choose agent, chat in this project
  N           agent chat in a folder you pick
  R           chat on a remote machine
  t           terminal tab here
  T           terminal anywhere: a folder,
              or a remote machine
  c           start the agent in that terminal
  S           plain ssh tab
This chat
  i           attach clipboard image (no send)
  r           rename
  a           move to another account
  m           move to another project
  d           close it; a closed one is deleted
  D           delete: close and drop in one go
  x           like d, but stops a remote chat
              (d only hides a remote one here)
Several at once
  v           start selecting, j k extend
  d D x m     apply to all selected
  esc         stop selecting
View
  f           find a chat across all machines
  :           search commands
  !           activity / machine tree
  h l / ← →   fold / expand machine or folder
  enter       toggle selected heading
  z Z         fold this folder / machine
  ]           next chat needing attention
  b  B        back / forward through chats
  /           filter, esc clears
  p  P        cycle projects / type one
  H           closed chats, enter resumes
  A           preferred account in the chooser
  q           quit, chats keep running
From anywhere: {lead} then
  w           panel <-> chat
  j k         next / previous chat
  n t r       new chat / terminal / remote
  p           find a chat
  i           attach image to the displayed chat
  space       command palette
  ]           next chat needing attention
  b  B        back / forward through chats
  c           agent in this terminal
  a           switch account
  F           full mode: the chat fills the
              window; again to come back
  [           scroll back
  backspace   send a real {lead}
"""


def age(ts):
    try:
        s = max(0, int(time.time()) - int(float(ts)))
    except ValueError:
        return ""
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit}"
    return "now"


class Sidebar:
    def __init__(self, scr, project, account, open_id):
        self.scr = scr
        self.frame = render.Frame(scr)
        self.scroll = 0
        self.cfg = store.config()
        self.pane = os.environ.get("TMUX_PANE", "")
        self.win = mux.tmux("display-message", "-p", "-t", self.pane, "#{window_id}")
        self.ui = mux.tmux("display-message", "-p", "-t", self.pane, "#{session_name}")
        self.cwd = os.getcwd()
        self.project = project or None  # None = all projects
        accs = list(store.accounts())
        self.account = account if account in accs else store.default_account()
        self.hit = {}  # screen line -> chat id, for the mouse
        self.rows, self.view, self.plist = [], [], []
        self.status = {}  # id -> display status
        self.miss = {}
        self.fg = {}  # id -> agent running by hand in a terminal tab
        self.rfg = {}  # the same for terminals on remotes
        self.draft, self.rdraft = set(), set()  # chats with unsent text typed in
        self.seen_at = {}  # id -> time of last status change
        self.sel = None
        self.vanchor = None  # where a visual (v) selection started
        self.current = None
        self.focused = False
        self.filter = ""
        self.history = False
        self.activity = False  # new panels start with the machine/folder tree
        self.folded = self.load_folds()
        self.navigation = navigation.History()
        self.mode = "list"  # list | input | menu | confirm | help
        self.msg, self.msg_until = "", 0
        self.attachment_job = None
        self.attachment_results = queue.SimpleQueue()
        self.prompt, self.buf, self.on_done, self.live = "", "", None, False
        self.menu, self.menu_i, self.on_pick = [], 0, None
        self.rerr, self.raccts, self.rts, self.rlimit = {}, {}, {}, set()
        self.ragents = {}  # host -> {account: agent}, from the remote's accounts
        self.pushed, self.last_key = set(), 0
        m = re.search(r"(\d+\.\d+)", mux.tmux("-V"))
        self.tmux_version = float(m.group(1)) if m else 0.0
        self.sync_wake = threading.Event()
        threading.Thread(target=self.sync_loop, daemon=True).start()
        self.tick = 0
        self.last_poll = 0
        self.poll()
        if open_id:
            self.sel = open_id
            self.history = True
            target = next((r for r in self.rows if r["id"] == open_id), None)
            if target:
                self.reveal(target)
            self.rebuild()
            self.open(True)
            self.history = False

    # -- data ---------------------------------------------------------------
    def say(self, msg, secs=4):
        self.msg, self.msg_until = msg, time.time() + secs

    def poll(self):
        self.last_poll = time.time()
        self.rows = store.load()
        # show a chat's flags by their preset name when they have one
        self.flag_names = {f: "@" + n for n, _, f in store._presets()}
        self.plist = mux.panes()
        mux.fit_pool(self.win, self.pane, self.plist)
        bypane = {p["id"]: p for p in self.plist if p["id"]}
        slot = mux.slot_pane(self.win, self.pane, self.plist)
        self.current, self.focused = None, False
        for p in self.plist:
            if p["pane"] == slot and p["id"]:
                self.current, self.focused = p["id"], p["active"]
        if self.current and self.focused:
            self.navigation.visit(self.current)
        live = []
        for r in self.rows:
            if r["state"] != "open":
                continue
            p = bypane.get(r["id"])
            if r["kind"] == "remote":  # status arrives through sync()
                if p and p["dead"]:
                    mux.drop_pane(r["id"], self.plist)
                cur = store.get_status(r["id"])
                if cur["status"] == "done" and r["id"] == self.current and self.focused:
                    cur = self.acknowledge(r, cur)
                self.seen_at[r["id"]] = cur["ts"]
                self.status[r["id"]] = ("limit" if r["id"] in self.rlimit
                                        else cur["status"])
                continue
            if p and p["dead"]:
                mux.close_chat(r["id"], self.plist)
                r["state"] = "closed"
            elif not p:
                if time.time() - float(r["updated"] or 0) > 3:
                    store.update(r["id"], state="closed")
                    r["state"] = "closed"
            else:
                live.append((r, p))
        shots = mux.capture_many([p["pane"] for _, p in live])
        typed = mux.drafts(shots)
        self.draft = {r["id"] for r, p in live if p["pane"] in typed
                      and r["kind"] in store.AGENTS}
        now = time.time()
        for r, p in live:
            id_, text = r["id"], shots.get(p["pane"], "")
            st = store.get_status(id_)
            cur, old = st["status"], now - st["ts"]
            hooked = store.hooked(id_)
            seen = track.seen(text)
            if r["kind"] == "agy" and hooked:
                # AGY sends its full state via the title script. A quiet
                # terminal does not mean that its current turn has finished.
                seen = cur if cur in ("working", "waiting") else None
            self.fg[id_] = track.agent_in(r, p)
            if track.at_prompt(r, p):
                # only a shell: whatever an agent left on the screen is old
                seen, text = None, ""
                if cur != "idle":
                    cur = "idle"
                    store.set_status(id_, cur, "screen")
            # a chat with hooks is told its state; the screen only fills gaps,
            # so it waits a moment. Without hooks the screen is all there is.
            wait = 2 if hooked else 0.3
            if seen == "working":
                self.miss[id_] = 0
                # straight after a question, working means it was answered
                if cur != "working" and old > (0.5 if cur == "waiting" else wait):
                    cur = "working"
                    store.set_status(id_, cur, "screen")
            elif seen == "waiting":
                self.miss[id_] = 0
                if cur != "waiting" and old > wait:
                    cur = "waiting"
                    store.set_status(id_, cur, "screen")
            else:
                self.miss[id_] = self.miss.get(id_, 0) + 1
                if self.miss[id_] >= 2 and track.quiet_done(
                        {**st, "status": cur}, hooked, old, 4 if hooked else 2):
                    cur = "done"
                    store.set_status(id_, cur, "screen")
            looking = id_ == self.current and self.focused
            # looking at it clears "finished" at once. "asking" stays for as
            # long as the question is on the screen; it is only dropped when
            # the box has gone without an answer (dismissed with esc).
            if looking and cur == "done":
                st = self.acknowledge(r)
                cur = st["status"]
            elif (looking and cur == "waiting" and seen is None
                  and old > 10 and self.miss[id_] >= 3):
                cur = "idle"
                store.set_status(id_, cur, "seen")
            self.seen_at[id_] = st["ts"]
            self.status[id_] = ("limit" if seen != "working" and track.limit(text)
                                else cur)
            track.follow(r, p)
        self.rebuild()

    # -- remotes ------------------------------------------------------------
    def acknowledge(self, row, st=None):
        st = store.get_status(row["id"]) if st is None else st
        if st["status"] == "done":
            is_remote = row["kind"] == "remote"
            if store.mark_seen(row["id"], st["ts"], pending=is_remote):
                if is_remote:
                    self.sync_wake.set()
                return {**st, "status": "idle", "src": "seen"}
            return store.get_status(row["id"])
        return st

    def sync_loop(self):
        while True:
            self.sync_wake.clear()
            for name in remote.remotes():
                try:
                    self.sync(name)
                except Exception as e:
                    store.log(f"sync {name}: {e!r}")
            self.sync_wake.wait(3)

    def sync(self, name):
        """Mirror the remote's open chats into local rows."""
        local = {r["sid"]: r for r in store.load()
                 if r["kind"] == "remote" and r["host"] == name}
        visits = [(rid, row["id"], store.pending_seen(row["id"]))
                  for rid, row in local.items()]
        visits = [(rid, id_, ts) for rid, id_, ts in visits if ts is not None]
        if visits:
            rc, _, _ = remote.run(name, ["seen", *[
                f"{rid}:{ts:.6f}" for rid, _, ts in visits]])
            if not rc:
                for _, id_, ts in visits:
                    store.clear_pending_seen(id_, ts)
        rc, out, err = remote.run(name, ["dump"])
        if rc or not out.startswith("V\t"):
            self.rerr[name] = (err or "unreachable")[:60]
            return
        self.rerr.pop(name, None)
        theirs = out.split("\n", 1)[0].split("\t")[2:3]
        if (theirs != [remote.code_version()] and name not in self.pushed
                and self.cfg.get("auto_update") != "off"):
            self.pushed.add(name)  # once per run: keep the remote on our version
            rc, _, err = remote.install(name)
            self.say(f"{name}: " + ("scl updated" if not rc else f"update failed {err}"), 6)
        accts, agents, alive = [], {}, set()
        lines = out.splitlines()
        # The remote's answer is data from another machine: check every field
        # and cap how much of it we take.
        for line in lines[:400]:
            f = [store.clean(x)[:200] for x in line.split("\t")]
            if f[0] == "A" and len(f) > 1 and remote.NAME.match(f[1]):
                accts.append(f[1])
                if len(f) > 2 and f[2] in store.AGENTS:
                    agents[f[1]] = f[2]
            elif f[0] == "S" and len(f) >= 10:
                rid, project, account, kind, title, cwd, status, ts, lim = f[1:10]
                if not remote.RID.match(rid) or status not in remote.STATUSES:
                    continue
                try:
                    stamp = float(ts)
                except ValueError:
                    continue
                if not math.isfinite(stamp) or stamp < 0:
                    continue
                alive.add(rid)
                row = local.get(rid)
                if row and row["state"] == "hidden":
                    continue
                new = {"project": f"{name}:{project}", "cwd": cwd, "state": "open",
                       "account": account if kind in store.AGENTS else "terminal"}
                if not row:
                    row = store.add(kind="remote", host=name, sid=rid, title=title,
                                    tsrc="auto", **new)
                else:
                    if row["tsrc"] != "user":
                        new["title"] = title
                    if any(row.get(k) != v for k, v in new.items()):
                        store.update(row["id"], **new)
                if kind in store.AGENTS:
                    agents.setdefault(account, kind)  # older remotes omit A's agent
                # A receipt changes done -> idle without changing the event's
                # timestamp. Preserve the owner's timestamp for future visits.
                if self.rts.get(row["id"]) != (ts, status):
                    self.rts[row["id"]] = (ts, status)
                    if status == "done" and store.pending_seen(row["id"]) == stamp:
                        status = "idle"
                    store.set_status(row["id"], status, "remote", ts=stamp)
                (self.rlimit.add if lim == "1" else self.rlimit.discard)(row["id"])
                (self.rdraft.add if f[11:12] == ["1"] else self.rdraft.discard)(row["id"])
                self.rfg[row["id"]] = f[10] if len(f) > 10 and f[10] in store.AGENTS else ""
        for rid, row in local.items():
            # A truncated reply cannot prove an unlisted chat has closed.
            if len(lines) <= 400 and rid not in alive and row["state"] == "open":
                mux.drop_pane(row["id"])
                store.update(row["id"], state="closed")
        self.raccts[name] = accts
        self.ragents[name] = agents

    def rebuild(self):
        f = self.filter.lower()
        view = []
        for r in self.rows:
            if r["state"] == "hidden":
                continue
            if r["state"] != "open" and not self.history:
                continue
            if self.project and r["project"] != self.project:
                continue
            if f and f not in f"{r['title']} {r['cwd']} {r['project']} {r['host']}".lower():
                continue
            view.append(r)
        view.sort(key=lambda r: ((self.activity_group(r)[0] if self.activity else 0),
                                 self.machine_folder(r)[0] != "local",
                                 self.machine_folder(r)[0].casefold(), self.machine_folder(r)[0],
                                 self.machine_folder(r)[1].casefold(), self.machine_folder(r)[1],
                                 r["state"] != "open",
                                 int(r["created"] or 0) if r["state"] == "open"
                                 else -int(r["updated"] or 0)))
        self.view = view
        ids = self.tree_items()
        if self.vanchor not in ids:
            self.vanchor = None
        if self.sel not in ids:
            visible = self.visible_rows()
            self.sel = self.current if self.current in ids else (visible[0]["id"] if visible else ids[0] if ids else None)

    def row(self):
        for r in self.view:
            if r["id"] == self.sel:
                return r
        return None

    def projects(self):
        return sorted({r["project"] for r in self.rows if r["project"]
                       and (self.history or r["state"] == "open")}, key=str.lower)

    # -- actions ------------------------------------------------------------
    @staticmethod
    def load_folds():
        try:
            saved = json.loads(store.state("folded_groups", "[]"))
            return {tuple(key) for key in saved if isinstance(key, list)
                    and len(key) in (2, 3) and all(isinstance(x, str) for x in key)
                    and ((key[0] == "machine" and len(key) == 2)
                         or (key[0] == "folder" and len(key) == 3))}
        except (ValueError, TypeError):
            return set()

    def save_folds(self):
        store.set_state("folded_groups", json.dumps(sorted(self.folded)), raw=True)

    def reveal(self, row):
        machine, folder = self.machine_folder(row)
        parents = {("machine", machine), ("folder", machine, folder)}
        if self.folded & parents:
            self.folded -= parents
            self.save_folds()

    def tree_items(self):
        return [item["key"] if isinstance(item, dict) else item[0]["id"]
                for item in self.list_lines()[0] if item is not None
                and (isinstance(item, dict) and item.get("key") is not None
                     or isinstance(item, tuple) and item[1] == 0)]

    def visible_rows(self):
        return [item[0] for item in self.list_lines()[0] if isinstance(item, tuple) and item[1] == 0]

    def fold(self, key, closed=None):
        if self.activity or self.project or not isinstance(key, tuple):
            return
        if closed is None:
            closed = key not in self.folded
        (self.folded.add if closed else self.folded.discard)(key)
        self.sel, self.vanchor = key, None
        self.save_folds()
        self.rebuild()

    def fold_selected(self, machine=False):
        row = self.row()
        if row:
            host, folder = self.machine_folder(row)
            key = ("machine", host) if machine else ("folder", host, folder)
        elif isinstance(self.sel, tuple):
            key = ("machine", self.sel[1]) if machine else self.sel
        else:
            return
        self.fold(key)

    def tree_left(self):
        if isinstance(self.sel, tuple):
            if self.sel not in self.folded:
                self.fold(self.sel, True)
            elif self.sel[0] == "folder":
                self.sel = ("machine", self.sel[1])
        elif self.row() and not self.activity and not self.project:
            self.sel = ("folder", *self.machine_folder(self.row()))

    def tree_right(self):
        if isinstance(self.sel, tuple):
            if self.sel in self.folded:
                self.fold(self.sel, False)
            else:
                self.move(1)
        else:
            self.open(True)

    def machine_folder(self, row):
        machine = row["host"] if row["kind"] == "remote" else "local"
        folder = row["project"]
        prefix = machine + ":"
        if row["kind"] == "remote" and folder.startswith(prefix):
            folder = folder[len(prefix):]
        return machine, folder

    def display_status(self, row):
        if row["state"] != "open":
            return "closed"
        if row["kind"] == "remote" and row["host"] in self.rerr:
            return "offline"
        return self.status.get(row["id"], "idle")

    def activity_group(self, row):
        status = self.display_status(row)
        return {"waiting": (0, "Needs you", "yellow"), "limit": (0, "Needs you", "yellow"),
                "done": (1, "Finished · unread", "green"), "working": (2, "Working", "cyan"),
                "offline": (4, "Offline · cached", "red"),
                "closed": (5, "Closed", "soft")}.get(status, (3, "Idle", "soft"))

    def toggle_activity(self):
        self.activity = not self.activity
        self.rebuild()
        self.say("activity: needs you → finished → working" if self.activity else "grouped by machine, then folder")

    def jump(self, id_):
        self.rows = store.load()
        row = next((r for r in self.rows if r["id"] == id_ and r["state"] == "open"), None)
        if not row:
            return self.say("that chat is no longer open")
        if self.project and row["project"] != self.project:
            self.project = None
        self.filter, self.vanchor, self.sel = "", None, id_
        self.reveal(row)
        self.rebuild()
        self.open(True)

    def navigate(self, direction):
        self.rows = store.load()
        available = {r["id"] for r in self.rows if r["state"] == "open"}
        id_ = self.navigation.step(direction, available)
        if id_:
            self.jump(id_)
        else:
            self.say("no earlier chat" if direction < 0 else "no later chat")

    def next_attention(self):
        # Global, even when the list is filtered to a project. Only opening
        # the target acknowledges a completion; browsing the picker does not.
        self.poll()
        rows = [r for r in self.rows if self.display_status(r) in ("waiting", "limit", "done")]
        rows.sort(key=lambda r: (self.activity_group(r)[0], r["project"].casefold(), r["created"]))
        ids = [r["id"] for r in rows]
        if not ids:
            return self.say("all caught up — nothing needs you")
        index = (ids.index(self.current) + 1) % len(ids) if self.current in ids else 0
        self.jump(ids[index])

    def search(self, title, items, chosen):
        result = self.popup("search", title, min(19, max(11, 6 + len(items))), 80,
                            items=json.dumps(items))
        if result is None:
            try:
                answer = popup.Search(self.scr, title, popup.HINTS["search"], False).run(items)
                result = (answer is not None, answer)
            finally:
                self.scr.bkgd(" ", theme.c("fg"))
                self.frame.invalidate()
                self.scr.clearok(True)
                self.last_poll = 0
        if result[0] and any(item["id"] == result[1] for item in items):
            chosen(result[1])

    def switcher(self):
        self.poll()
        recent = {id_: i for i, id_ in enumerate(self.navigation.recent())}
        rows = [r for r in self.rows if r["state"] == "open"]
        rows.sort(key=lambda r: (recent.get(r["id"], len(recent)), r["project"].casefold(), r["title"].casefold()))
        items = []
        for row in rows:
            status = self.display_status(row)
            detail = " · ".join(x for x in (
                "current" if row["id"] == self.current else "recent" if row["id"] in recent else "",
                navigation.STATUS[status], row["project"] or "this machine", row["account"], row["cwd"]) if x)
            items.append({"id": row["id"], "label": row["title"], "detail": detail, "status": status,
                          "keywords": f"{row['id']} {row['host']} {row['kind']} {self.rfg.get(row['id'], '')} "
                                      f"{self.ragents.get(row['host'], {}).get(row['account'], '')}"})
        self.search("Go to chat · all machines", items, self.jump)

    def command_palette(self):
        actions = [
            ("find", "Go to chat", "f · search every machine, recent chats first", self.switcher),
            ("activity", "Show machines and folders" if self.activity else "Show activity overview", "! · toggle machine tree and activity", self.toggle_activity),
            ("attention", "Next chat needing attention", "] · questions, limits, unread completions", self.next_attention),
            ("back", "Go back", "b · previous visited chat", lambda: self.navigate(-1)),
            ("forward", "Go forward", "B · return through visited chats", lambda: self.navigate(1)),
            ("new", "New agent chat", "n · choose harness / account, then flags", lambda: self.key_list("n")),
            ("folder", "New chat in a folder", "N · choose a directory", lambda: self.key_list("N")),
            ("remote", "New chat on a remote machine", "R · choose a host", lambda: self.key_list("R")),
            ("terminal", "New terminal here", "t · shell in this project", lambda: self.key_list("t")),
            ("terminal_anywhere", "New terminal anywhere", "T · local folder or remote machine", self.terminal),
            ("history", "Hide closed chats" if self.history else "Show closed chats", "H · resume a previous conversation", lambda: self.key_list("H")),
            ("all", "Show all projects", "clear project and text filters", self.show_all),
            ("refresh", "Refresh remote statuses", "request a background sync", self.refresh_remotes),
            ("zoom", "Toggle full screen chat", f"{self.cfg['leader']} F · zoom / restore", lambda: mux.tmux("resize-pane", "-Z", "-t", f"{self.win}.{{right}}")),
            ("help", "Keyboard shortcuts", "? · all keys", self.show_help),
        ]
        if self.row():
            actions.append(("image", "Attach clipboard image", "i · paste image path without sending", self.attach_image))
            actions.append(("rename", "Rename selected chat", "r · change its title", lambda: self.key_list("r")))
        callbacks = {id_: callback for id_, _, _, callback in actions}
        self.search("Commands", [{"id": id_, "label": label, "detail": detail,
                                  "key": detail.partition(" · ")[0] if " · " in detail else ""}
                                 for id_, label, detail, _ in actions], lambda id_: callbacks[id_]())

    def attach_image(self, current=False):
        if self.attachment_job:
            return self.say("an image is already being attached")
        row = self.row()
        if current:
            plist = mux.panes()
            pane = mux.slot_pane(self.win, self.pane, plist)
            id_ = next((p["id"] for p in plist if p["pane"] == pane), None)
            row = store.get(id_) if id_ else None
        if not row or row["state"] != "open":
            return self.say("choose an open agent chat")
        row = dict(row)  # Keep the destination fixed if the user navigates away.
        self.attachment_job = (row["id"], self.sel, self.current, not current)
        self.say("attaching image…")

        def upload():
            try:
                attachments.attach(row)
                result = None
            except Exception as e:
                result = str(e) or "Could not attach image"
            self.attachment_results.put(result)

        threading.Thread(target=upload, daemon=True).start()

    def poll_attachment(self):
        try:
            error = self.attachment_results.get_nowait()
        except queue.Empty:
            return
        id_, selection, current, focus = self.attachment_job
        self.attachment_job = None
        if error:
            return self.say(error, 8)
        if focus and self.mode == "list" and (self.sel, self.current) == (selection, current):
            # A leader shortcut already leaves focus in the chat. A sidebar
            # action may focus its target only if the user is still here.
            if any(p["pane"] == self.pane and p["active"] for p in mux.panes()):
                self.jump(id_)
        self.say("image attached — message not sent", 6)

    def show_all(self):
        self.project, self.filter = None, ""
        self.rebuild()

    def refresh_remotes(self):
        self.sync_wake.set()
        self.last_poll = 0
        self.say("refreshing remote statuses…")

    def move(self, d):
        ids = [r["id"] for r in self.visible_rows()] if self.vanchor else self.tree_items()
        if ids:
            i = ids.index(self.sel) if self.sel in ids else 0
            self.sel = ids[max(0, min(len(ids) - 1, i + d))]

    def open(self, focus):
        r = self.row()
        if not r:
            return
        self.reveal(r)
        if r["kind"] == "remote" and not mux.pane_of(r["id"], self.plist):
            mux.spawn(r)  # ssh in and attach; the remote resumes it if closed
            self.plist = None
        elif r["state"] != "open":
            if r["kind"] in store.AGENTS and not mux.resumable(r):
                self.say("no saved conversation - starting it fresh")
            mux.spawn(r)
            self.plist = None
        mux.show(r["id"], self.win, self.pane, focus, self.plist)
        # A swap changes where both panes live. A second navigation key can
        # arrive before the next poll, so never reuse the pre-swap layout.
        self.plist = None
        # draw at once; the full refresh follows on the next idle tick
        self.current, self.focused, self.last_poll = r["id"], focus, 0
        if focus:
            self.navigation.visit(r["id"])
            st = self.acknowledge(r)
            if self.status.get(r["id"]) != "limit":
                self.status[r["id"]] = st["status"]

    def popup(self, kind, title, rows, width=64, **kw):
        """Show a centred float and wait for it. Returns (ok, value), or None
        when a popup cannot be shown (then callers fall back to the panel)."""
        out = store.HOME / f".popup-{os.getpid()}"
        try:
            out.unlink()
        except OSError:
            pass
        who = mux.tmux("list-clients", "-t", self.ui, "-F",
                       "#{client_name}\t#{client_width}\t#{client_height}")
        if not who:
            return None
        client, cw, ch = who.splitlines()[0].split("\t")
        fancy = self.tmux_version >= 3.3   # can turn off tmux's own square frame
        w = max(20, min(width, int(cw) - 4))
        h = max(3, min(rows + (2 if fancy else 4), int(ch) - 2))
        # Lists can be larger than a shell's per-argument limit. Keep them
        # in the private SCL directory rather than passing them on argv.
        items_file = store.HOME / f".popup-items-{os.getpid()}"
        if "items" in kw:
            items_file.write_text(kw.pop("items"))
            kw["items-file"] = str(items_file)
        cmd = shlex.join(["env", f"SCL_HOME={store.HOME}", f"SCL_SSH={remote.SSH}",
                          mux.SCL_BIN, "_popup", f"--kind={kind}", f"--title={title}",
                          f"--border={'1' if fancy else '0'}", f"--out={out}",
                          *[f"--{k}={v}" for k, v in kw.items()]])
        try:
            mux.tmux("display-popup", "-E", "-c", client, "-w", str(w), "-h", str(h),
                     *(["-B"] if fancy else []), cmd)
        finally:
            try:
                items_file.unlink()
            except FileNotFoundError:
                pass
        # display-popup -E waits for the child to exit. If it failed to start
        # or was closed externally, there is no answer file to wait for.
        self.frame.invalidate()
        self.scr.clearok(True)
        self.last_poll = 0
        try:
            text = out.read_text()
            out.unlink()
        except OSError:
            return None
        return (True, text[3:]) if text.startswith("ok\n") else (False, "")

    def choose_folder(self, title, start, host=""):
        """Folder picker. A path, "" if cancelled, None if no popup here."""
        res = self.popup("folder", title, 18, 76, initial=start, host=host)
        return None if res is None else res[1]

    def want_flags(self, kind, flags, again, account=None, agent=None):
        """Ask which flags a new chat gets. The menu lists the presets that
        work with every agent first, then this account's own, then flags
        typed lately; several can be ticked. True = asked (and `again` runs
        with the answer)."""
        if kind not in store.AGENTS or flags is not None or self.cfg.get("ask_flags") == "off":
            return False
        account = self.account if account is None else account
        agent = agent or store.agent_of(account)
        known = store.presets(account, agent=agent)
        recent = [r for r in store.recent_flags(agent)
                  if r not in [f for _, f, _ in known]]

        def typed(v, more=""):
            name, eq, rest = v.partition("=")
            saving = bool(eq) and name.isidentifier() and rest.strip()[:1] in ("-", "")
            if saving:
                v = rest.strip()     # name=--flags : keep them as a preset too
            try:
                shlex.split(v)
            except ValueError:
                return self.say("flags: unbalanced quote")
            if saving:
                store.set_preset(name, agent, v)
                self.say(f"saved preset {name} for {agent}" if v
                         else f"removed preset {name}")
            elif v:
                store.recent_flags(agent, add=v)
            store.set_state(f"preset_{agent}", name if saving and v else v)
            again(f"{more} {v}".strip())

        def type_them(more=""):
            self.ask("flags: ", lambda v: typed(v, more), "",
                     title=f"{agent} flags  (name=--flags saves a preset)")

        # (menu line, flags, what to remember as the last choice)
        rows = [("none", "", "")]
        rows += [(f"{n}\t{f}\t{'all' if every else ''}", f, n) for n, f, every in known]
        rows += [(f"{r}\ttyped before", r, r) for r in recent]
        rows += [("type flags…", None, "")]
        if len(rows) == 2:
            type_them()
            return True
        last = store.state(f"preset_{agent}")
        start = next((i for i, r in enumerate(rows) if last and r[2] == last), 0)

        def picked(marked, current):
            take = [rows[i] for i in marked if rows[i][1]] or (
                [rows[current]] if rows[current][1] else [])
            flags = " ".join(r[1] for r in take)
            if rows[current][1] is None:
                return type_them(flags)
            store.set_state(f"preset_{agent}", take[0][2] if take else "")
            again(flags)

        self.pick(f"Flags for the new {account or agent} chat", [r[0] for r in rows],
                  picked, start, 70, multi=True)
        return True

    def create(self, kind="claude", cwd=None, host="", flags=None, account=None):
        # no directory given: stay in the project of the selected chat
        sel, project = self.row(), None
        if not cwd and isinstance(self.sel, tuple):
            if self.sel[0] == "machine":
                return self.say("expand the machine and choose a folder")
            sel = next((r for r in self.view if self.machine_folder(r) == self.sel[1:]), None)
        rhost, _, rdir = (cwd or "").partition(":")  # "box:/some/dir"
        if cwd and rhost in remote.remotes():
            return self.create_remote(rhost, rdir or "~", kind, flags)
        if not cwd and sel and sel["kind"] == "remote":
            return self.create_remote(sel["host"], sel["cwd"], kind, flags)
        if kind in store.AGENTS and account is None:
            return self.local_account(lambda a, g: self.create(kind, cwd, host, flags, a))
        if self.want_flags(kind, flags, lambda v: self.create(kind, cwd, host, v, account),
                           account=account):
            return
        if cwd:
            cwd = os.path.abspath(os.path.expanduser(cwd))
        elif sel and os.path.isdir(sel["cwd"]):
            cwd, project = sel["cwd"], sel["project"]
        else:
            cwd = self.cwd
            if (kind == "claude" and self.project
                    and store.project_of(cwd) != self.project):
                return self.say("N to pick this project's directory")
        if not os.path.isdir(cwd):
            return self.say(f"no such directory: {cwd}")
        r = mux.new_chat(project, account or self.account, cwd, kind, host, flags=flags or "")
        if self.project:
            self.project = r["project"]
        self.filter = ""
        self.rows = store.load()
        self.sel = r["id"]
        self.reveal(r)
        mux.show(r["id"], self.win, self.pane, True)
        self.poll()

    def local_account(self, again):
        """Every new agent chat asks, even with one configured account."""
        accounts = store.agents()
        items = [f"{name}\t{agent}" for name, agent in accounts.items()]
        names = list(accounts)
        start = names.index(self.account) if self.account in accounts else 0
        def chosen(item):
            name = names[items.index(item)]
            again(name, accounts[name])
        self.pick("Agent / account on this machine", items, chosen, start, 60)

    def remote_account(self, host, again):
        """Always choose a remote login explicitly, showing which agent it runs."""
        if not self.raccts.get(host):
            self.sync(host)
        accounts = self.raccts.get(host, [])
        if not accounts:
            return self.say(f"{host}: {self.rerr.get(host) or 'no accounts available'}", 8)
        agents = self.ragents.get(host, {})
        items = [f"{a}\t{agents.get(a, 'choose agent next')}" for a in accounts]

        def chosen(item):
            account = accounts[items.index(item)]
            agent = agents.get(account)
            if agent:
                again(account, agent)
            else:  # old dumps may not report the agent for an unused account
                self.pick(f"Agent for {account} on {host}", list(store.AGENTS),
                          lambda v: again(account, v))

        self.pick(f"Agent / account on {host}", items, chosen, width=60)

    def create_remote(self, host, cwd, kind, flags=None, account=None, agent=None):
        if kind in store.AGENTS and account is None:
            return self.remote_account(host, lambda a, g: self.create_remote(
                host, cwd, kind, flags, a, g))
        # Use the chosen remote agent's presets, not the local default login.
        if self.want_flags(kind, flags,
                           lambda v: self.create_remote(host, cwd, kind, v, account, agent),
                           "", agent=agent):
            return
        args = ["new", "-d", cwd] + (["--shell"] if kind == "shell" else [])
        if account is not None:
            args += ["-a", account]
        if flags:
            args.append(f"--flags={flags}")
        slot = next((p for p in self.plist or []
                     if p["win"] == self.win and p["pane"] != self.pane), None)
        if slot:
            args.append(f"--size={slot['size']}")
        rc, out, err = remote.run(host, args, 30)
        if rc:
            return self.say(f"{host}: {err or 'failed'}", 8)
        rid = (out.strip().splitlines() or [""])[-1]
        self.sync(host)
        self.rows = store.load()
        for r in self.rows:
            if r["kind"] == "remote" and r["host"] == host and r["sid"] == rid:
                if self.project:
                    self.project = r["project"]
                self.filter, self.sel = "", r["id"]
                self.reveal(r)
                self.rebuild()
                self.open(True)

    def terminal(self):
        """A terminal anywhere: here, in a folder you pick, or on a remote
        machine. Needs no chat to exist first."""
        here = self.cwd.replace(os.path.expanduser("~"), "~", 1)
        here = "here\t" + (here if len(here) < 40 else "…" + here[-38:])
        items = [here, "in a folder…"] + [f"on {n}…" for n in remote.remotes()]

        def go(item):
            if item == here:
                return self.create("shell", cwd=self.cwd)
            if item.startswith("on "):
                return self.connect("shell", item[3:-1])
            path = self.choose_folder("New terminal", self.cwd)
            if path:
                self.create("shell", cwd=path)
            elif path is None:
                self.ask("dir: ", lambda v: v and self.create("shell", cwd=v),
                         self.cwd + "/")

        self.pick("New terminal", items, go, width=56)

    def connect(self, kind="claude", host=None):
        """Pick a remote, then a folder there, and start a chat (or, with
        kind "shell", a terminal) in it."""
        names = [host] if host else list(remote.remotes())
        if not names:
            return self.say("first: scl remote add NAME user@host", 8)
        what = "New terminal" if kind == "shell" else "New chat"

        def folder(host):
            last = [r["cwd"] for r in self.rows
                    if r["kind"] == "remote" and r["host"] == host and r["cwd"]]
            start = os.path.dirname(last[-1]) if last else "~"
            path = self.choose_folder(what, start, host)
            if path:
                self.create_remote(host, path, kind)
            elif path is None:
                self.ask(f"{host} dir: ", lambda v: v and self.create_remote(
                    host, v, kind), last[-1] if last else "~")

        if len(names) == 1:
            folder(names[0])
        else:
            self.pick("Remote machine", names, folder)

    def ask(self, prompt, on_done, initial="", live=False, title=""):
        if not live:  # a centred float; the panel's own line is the fallback
            res = self.popup("input", title or prompt.strip(": "), 1, initial=initial)
            if res is not None:
                if res[0]:
                    on_done(res[1].strip())
                return
        self.mode, self.prompt, self.buf = "input", prompt, initial
        self.on_done, self.live = on_done, live

    def pick(self, title, items, on_pick, start=0, width=44, multi=False):
        """Menu. With `multi` several items can be ticked and on_pick gets
        (ticked indexes, cursor index) instead of the item."""
        if not items:
            return
        res = self.popup("multi" if multi else "menu", title, len(items), width,
                         items=json.dumps(items), initial=start)
        if res is not None:
            if res[0] and multi:
                try:
                    d = json.loads(res[1])
                    on_pick([i for i in d["marked"] if 0 <= i < len(items)],
                            max(0, min(int(d["current"]), len(items) - 1)))
                except (ValueError, KeyError, TypeError):
                    pass
            elif res[0] and res[1] in items:
                on_pick(res[1])
            return
        if multi:  # in the panel itself there is no ticking: one item
            items = [x.split("\t")[0] for x in items]
            once = on_pick
            on_pick = lambda item: once([], items.index(item))
        self.mode, self.prompt, self.menu = "menu", title, items
        self.menu_i, self.on_pick = start, on_pick

    def confirm(self, prompt, on_yes, title="Are you sure?"):
        res = self.popup("confirm", title, 1, 50, initial=prompt)
        if res is not None:
            if res[0]:
                on_yes()
            return
        self.mode, self.prompt, self.on_done = "confirm", prompt, on_yes

    def show_help(self):
        text = HELP.format(lead=self.cfg["leader"])
        if self.popup("text", "scl keys", len(text.splitlines()), 52,
                      initial=text) is None:
            self.mode = "help"

    def start_claude(self):
        """Type `scl claude` into the selected terminal tab."""
        r = self.row()
        p = mux.pane_of(r["id"], self.plist) if r else None
        if p and r["kind"] == "remote" and r["account"] == "terminal":
            def start(account, agent):
                cmd = f"~/.local/bin/scl {agent} -a {shlex.quote(account)}"
                mux.tmux("send-keys", "-t", p["pane"], cmd, "Enter")
                mux.show(r["id"], self.win, self.pane, True)
                self.poll()
            return self.remote_account(r["host"], start)
        if not p or r["kind"] != "shell":
            return self.say("t opens a terminal, then c starts an agent in it")
        if p["cmd"] not in track.SHELLS:
            return self.say(f"terminal is busy running {p['cmd']}")
        def start(account, agent):
            mux.tmux("send-keys", "-t", p["pane"],
                     f"{shlex.quote(mux.SCL_BIN)} {agent} -a {shlex.quote(account)}", "Enter")
            mux.show(r["id"], self.win, self.pane, True)
            self.poll()
        self.local_account(start)

    def mouse(self):
        try:
            _, x, y, _, b = curses.getmouse()
        except curses.error:
            return
        if b & curses.BUTTON4_PRESSED:
            self.move(-1)
        elif b & getattr(curses, "BUTTON5_PRESSED", 0x200000):
            self.move(1)
        elif b & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED) and y in self.hit:
            self.sel = self.hit[y]
            if isinstance(self.sel, tuple):
                self.fold(self.sel)
            elif not self.vanchor:  # while selecting, a click extends the range
                self.open(True)

    def do_switch(self, name):
        r = self.row()
        if r["kind"] == "remote":
            rc, _, err = remote.run(r["host"], ["switch", r["sid"], name], 30)
            err = (err or "failed") if rc else ""
        else:
            err = mux.switch_account(r["id"], name)
        self.say(err or f"now on {name} - choose 'Copy to' in the chat", 8)
        if not err:
            mux.show(r["id"], self.win, self.pane, False)
        self.poll()

    def chosen(self):
        """The rows an action applies to: the visual selection, or the one
        under the cursor."""
        visible = self.visible_rows()
        ids = [r["id"] for r in visible]
        if self.vanchor in ids and self.sel in ids:
            a, b = sorted((ids.index(self.vanchor), ids.index(self.sel)))
            return visible[a:b + 1]
        r = self.row()
        return [r] if r else []

    def delete(self, k):
        """d: close what is open, drop what is closed. D: stop and drop in
        one go. x: like d, but really stops a remote chat. Asks only when
        something still running would be stopped."""
        rows = self.chosen()
        if not rows:
            return
        stops = [r for r in rows if r["state"] == "open" and (
            r["kind"] != "remote" or k in "xD")]
        go = lambda: self.delete_rows(rows, k)
        if not stops:
            return go()
        what = (f"'{stops[0]['title'][:28]}'" if len(stops) == 1
                else f"{len(stops)} running chats")
        verb = "Delete" if k == "D" else "Stop" if stops[0]["kind"] == "remote" else "Close"
        self.confirm(f"{verb} {what}?", go, f"{verb} chat" + ("s" if len(stops) > 1 else ""))

    def delete_rows(self, rows, k):
        n = {"closed": 0, "deleted": 0, "hidden": 0, "stopped": 0}
        for r in rows:
            if r["kind"] == "remote":
                mux.drop_pane(r["id"])
                if k in "xD" and r["state"] == "open":  # really stop it there
                    rc, _, err = remote.run(r["host"], ["close", r["sid"]], 30)
                    if rc:
                        self.say(f"{r['host']}: {err or 'failed'}", 6)
                        continue
                    store.update(r["id"], state="closed")
                    n["stopped"] += 1
                else:  # only forget it here; it keeps running over there
                    store.update(r["id"], state="hidden")
                    n["hidden"] += 1
                continue
            was_open = r["state"] == "open"
            if was_open:
                mux.close_chat(r["id"])
                n["closed"] += 1
            if k == "D" or not was_open:
                store.forget(r["sid"])  # so `scl import` leaves it out
                store.remove(r["id"])
                n["deleted"] += 1
                n["closed"] -= was_open
        self.vanchor = None
        self.say(", ".join(f"{v} {w}" for w, v in n.items() if v)
                 + (" (still running there)" if n["hidden"] else ""), 5)
        self.poll()

    def set_project(self, name):
        self.project = name.strip() or None
        self.rebuild()
        self.say(f"showing {self.project or 'all projects'}")

    def key(self, k):
        if k == "\x19":  # leader i targets the displayed chat, even while browsing
            self.attach_image(current=True)
        elif k == curses.KEY_MOUSE:
            if self.mode == "list":
                self.mouse()
        elif self.mode == "help":
            self.mode = "list"
        elif self.mode == "input":
            self.key_input(k)
        elif self.mode == "menu":
            self.key_menu(k)
        elif self.mode == "confirm":
            self.mode = "list"
            if k in ("y", "Y"):
                self.on_done()
        else:
            self.key_list(k)

    def key_input(self, k):
        if k in ("\n", "\r", curses.KEY_ENTER):
            self.mode = "list"
            if not self.live:
                self.on_done(self.buf.strip())
        elif k == "\x1b":
            self.mode = "list"
            if self.live:
                self.on_done("")
        else:
            if k in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                self.buf = self.buf[:-1]
            elif k == "\x15":
                self.buf = ""
            elif isinstance(k, str) and k.isprintable():
                self.buf += k
            if self.live:
                self.on_done(self.buf)

    def key_menu(self, k):
        n = len(self.menu)
        if k in ("j", curses.KEY_DOWN):
            self.menu_i = (self.menu_i + 1) % n
        elif k in ("k", curses.KEY_UP):
            self.menu_i = (self.menu_i - 1) % n
        elif isinstance(k, str) and k.isdigit() and 1 <= int(k) <= n:
            self.mode = "list"
            self.on_pick(self.menu[int(k) - 1])
        elif k in ("\n", "\r", curses.KEY_ENTER, "l"):
            self.mode = "list"
            self.on_pick(self.menu[self.menu_i])
        elif k in ("\x1b", "q", "h"):
            self.mode = "list"

    def key_list(self, k):
        r = self.row()
        accs = list(store.accounts())
        if k in ("f", "\x06"):
            self.switcher()
        elif k == "i":
            self.attach_image()
        elif k == ":":
            self.command_palette()
        elif k == "!":
            self.toggle_activity()
        elif k == "]":
            self.next_attention()
        elif k in ("b", "B"):
            self.navigate(-1 if k == "b" else 1)
        elif k in ("j", curses.KEY_DOWN):
            self.move(1)
        elif k in ("k", curses.KEY_UP):
            self.move(-1)
        elif k == "g":
            self.move(-10 ** 6)
        elif k == "G":
            self.move(10 ** 6)
        elif k in ("h", curses.KEY_LEFT):
            self.tree_left()
        elif k in ("l", curses.KEY_RIGHT):
            self.tree_right()
        elif k in ("z", "Z"):
            self.fold_selected(k == "Z")
        elif k in ("\n", "\r", curses.KEY_ENTER):
            self.fold(self.sel) if isinstance(self.sel, tuple) else self.open(True)
        elif k in (" ", "o"):
            self.fold(self.sel) if isinstance(self.sel, tuple) else self.open(False)
        elif k in ("\x0e", "\x10"):  # ctrl-n / ctrl-p, sent by leader j / k
            ids = [x["id"] for x in self.visible_rows()]
            if ids:
                i = ids.index(self.current) if self.current in ids else ids.index(self.sel) if self.sel in ids else 0
                self.sel = ids[max(0, min(len(ids) - 1, i + (1 if k == "\x0e" else -1)))]
                self.open(True)
        elif isinstance(k, str) and k.isdigit() and k != "0":
            visible = self.visible_rows()
            if int(k) <= len(visible):
                self.sel = visible[int(k) - 1]["id"]
                self.open(True)
        elif k == "n":
            self.create()
        elif k == "N":
            path = self.choose_folder("New chat", os.path.dirname(
                r["cwd"]) if r and r["kind"] != "remote" and r["cwd"] else self.cwd)
            if path:
                self.create(cwd=path)
            elif path is None:
                self.ask("dir: ", lambda v: v and self.create(cwd=v), self.cwd + "/")
        elif k in ("t", "s"):
            self.create("shell")
        elif k == "T":
            self.terminal()
        elif k == "c":
            self.start_claude()
        elif k == "S":
            self.ask("ssh ", lambda v: v and self.create("ssh", host=v),
                     title="ssh to (user@host)")
        elif k == "r" and r:
            self.ask("name: ", lambda v: v and (store.update(
                r["id"], title=v, tsrc="user"), self.poll()), r["title"],
                title="Rename chat")
        elif k in ("v", "V") and r:
            self.vanchor = None if self.vanchor else self.sel
        elif k in ("d", "x", "D") and r:
            self.delete(k)
        elif k == "a" and r and r["kind"] == "remote":
            ra = self.raccts.get(r["host"]) or []
            if r["account"] == "terminal" or not ra:
                self.say("no account to switch for this one")
            else:
                self.pick(f"Account on {r['host']}", ra, self.do_switch,
                          ra.index(r["account"]) if r["account"] in ra else 0)
        elif k == "a" and r:
            kinds = store.agents()
            same = [a for a in accs if kinds[a] == r["kind"]]
            if r["kind"] not in store.AGENTS:
                self.say("only agent chats have an account")
            elif len(same) < 2:
                self.say(f"no other {r['kind']} account (scl accounts adds one)", 6)
            else:
                self.pick("Move chat to account", same, self.do_switch,
                          same.index(r["account"]) if r["account"] in same else 0)
        elif k == "A":
            def use(name):
                self.account = name
                store.set_state("account", name)
                self.say(f"chooser starts on {name}")
            if len(accs) <= 2:
                use(accs[(accs.index(self.account) + 1) % len(accs)])
            else:
                self.pick("Account for new chats", accs, use, accs.index(self.account))
        elif k == "p":
            opts = [None] + self.projects()
            self.set_project(opts[(opts.index(self.project) + 1) % len(opts)
                                  if self.project in opts else 0] or "")
        elif k == "P":
            self.ask("project: ", self.set_project, title="Show project (empty = all)")
        elif k == "m" and r:
            rows = self.chosen()

            def move(v):
                for x in rows if v else []:
                    store.update(x["id"], project=v)
                self.vanchor = None
                self.poll()
            self.ask("move to project: ", move, title="Move chat to project" if len(
                rows) == 1 else f"Move {len(rows)} chats to project")
        elif k == "/":
            def live(v):
                self.filter = v
                self.rebuild()
            self.ask("/", live, self.filter, live=True)
        elif k == "\x1b" and self.vanchor:
            self.vanchor = None
        elif k == "\x1b":
            self.filter = ""
            self.rebuild()
        elif k == "H":
            self.history = not self.history
            self.rebuild()
        elif k == "R":
            self.connect()
        elif k == "?":
            self.show_help()
        elif k == "q":
            mux.destroy_ui(self.ui)
            raise SystemExit(0)

    # -- drawing ------------------------------------------------------------
    def put(self, y, x, s, attr=0):
        """Write text; returns the column after it."""
        return self.frame.put(y, x, s, attr)

    def flag_text(self, flags):
        """A chat's flags, with the parts that are presets shown as @name."""
        for f in sorted(self.flag_names, key=len, reverse=True):
            flags = flags.replace(f, self.flag_names[f])
        return flags

    def bullet(self, r, bg=""):
        T = theme.c
        if r["state"] != "open":
            return "·", T("faint", bg)
        s = self.display_status(r)
        return {"working": (SPIN[self.tick % len(SPIN)], T("cyan", bg)),
                "done": ("●", T("green", bg) | curses.A_BOLD),
                "waiting": ("●", T("yellow", bg) | curses.A_BOLD),
                "limit": ("!", T("red", bg) | curses.A_BOLD),
                "offline": ("×", T("red", bg))}.get(s, ("○", T("faint", bg)))

    def hints(self, y, pairs):
        x = 1
        for key, label in pairs:
            x = self.put(y, x, key, theme.c("blue") | curses.A_BOLD)
            x = self.put(y, x + 1, label, theme.c("soft")) + 2

    def row_agent(self, row):
        if row["kind"] == "remote":
            return (self.rfg.get(row["id"]) or
                    self.ragents.get(row["host"], {}).get(row["account"]) or row["account"])
        if row["kind"] == "shell":
            return self.fg.get(row["id"]) or "terminal"
        return row["kind"]

    def rule(self, y, label="", colour="faint"):
        w = self.frame.w
        self.put(y, 1, "─" * max(0, w - 2), theme.c("faint"))
        if label:
            self.put(y, 2, f" {label} ", theme.c(colour))

    def draw_header(self):
        T, B, w = theme.c, curses.A_BOLD, self.frame.w
        self.put(0, 0, " " * w, T("fg", "bar"))
        self.put(0, 0, " SCL ", T("ink", "badge") | B)
        self.put(0, 6, "activity" if self.activity else "machines", T("blue", "bar") | B)
        count = str(len(self.view))
        self.put(0, max(16, w - len(count) - 2), count, T("soft", "bar"))
        scope = self.project or "All machines"
        self.put(1, 2, render.clip(scope, w - 4, True), T("fg") | B)
        counts = {}
        for row in self.view:
            status = self.display_status(row)
            counts[status] = counts.get(status, 0) + 1
        x = 2
        for state, icon, colour in (("working", "◌", "cyan"), ("waiting", "?", "yellow"),
                                    ("done", "●", "green"), ("limit", "!", "red"),
                                    ("offline", "×", "red")):
            if counts.get(state):
                x = self.put(2, x, f"{icon} {counts[state]}  ", T(colour))
        if x == 2:
            self.put(2, x, "No pending activity", T("soft"))
        self.rule(3)

    def list_lines(self):
        lines, number = [], 0

        def chats(rows):
            nonlocal number
            for row in rows:
                number += 1
                lines.extend(((row, 0, number), (row, 1, number)))

        def heading(name, colour, depth, rows, key=None):
            counts = {}
            for row in rows:
                status = self.display_status(row)
                counts[status] = counts.get(status, 0) + 1
            item = {"heading": name, "colour": colour, "depth": depth,
                    "count": len(rows), "counts": counts, "key": key,
                    "folded": key in self.folded if key else False}
            lines.append(item)
            return item["folded"]

        if self.activity:
            groups = {}
            for row in self.view:
                groups.setdefault(self.activity_group(row), []).append(row)
            for (_, name, colour), rows in groups.items():
                if lines:
                    lines.append(None)
                heading(name, colour, 0, rows)
                chats(rows)
        elif self.project:
            chats(self.view)
        else:
            machines = {}
            for row in self.view:
                host, folder = self.machine_folder(row)
                machines.setdefault(host, {}).setdefault(folder, []).append(row)
            for host, folders in machines.items():
                if lines:
                    lines.append(None)
                rows = [row for rows in folders.values() for row in rows]
                if heading(host, "blue", 0, rows, ("machine", host)):
                    continue
                for folder, rows in folders.items():
                    if not heading(folder, "cyan", 1, rows, ("folder", host, folder)):
                        chats(rows)
        selected = next((i for i, item in enumerate(lines)
                         if isinstance(item, dict) and item.get("key") == self.sel and self.sel is not None
                         or isinstance(item, tuple) and item[0]["id"] == self.sel), 0)
        return lines, selected

    def draw_list(self, top, room):
        T, B, w = theme.c, curses.A_BOLD, self.frame.w
        self.hit = {}
        lines, selected = self.list_lines()
        self.scroll = render.viewport(self.scroll, selected, len(lines), room,
                                      1 if isinstance(self.sel, tuple) else 2)
        picked = {r["id"] for r in self.chosen()} if self.vanchor else set()
        indent = 2 if not self.activity and not self.project else 0
        for y, item in enumerate(lines[self.scroll:self.scroll + room], top):
            if item is None:
                continue
            if isinstance(item, dict):
                count = str(item["count"])
                name = item["heading"] or "Unsorted"
                x = 1 + item["depth"] * 2
                bg = "sel" if item["key"] is not None and item["key"] == self.sel else ""
                if item["key"] is not None:
                    self.hit[y] = item["key"]
                self.put(y, 0, " " * w, T("fg", bg))
                if bg:
                    self.put(y, 0, "▎", T("cyan", bg))
                badges = []
                if item["folded"]:
                    for status, symbol, colour in (("waiting", "?", "yellow"), ("limit", "!", "red"),
                                                   ("done", "●", "green"), ("working", "◌", "cyan"),
                                                   ("offline", "×", "red")):
                        if item["counts"].get(status):
                            badges.append((f"{symbol}{item['counts'][status]}", colour))
                badges.append((count, "faint"))
                while sum(render.width(text) + 1 for text, _ in badges) > w - x - 10 and len(badges) > 1:
                    badges.pop(-2)
                right = w - 1 - sum(render.width(text) + 1 for text, _ in badges)
                self.put(y, x, "▸" if item["folded"] else "▾", T(item["colour"], bg))
                self.put(y, x + 2, render.clip(name, right - x - 3, True), T(item["colour"], bg) | B)
                for text, colour in badges:
                    right = self.put(y, right, text, T(colour, bg)) + 1
                continue
            row, part, number = item
            chosen = row["id"] == self.sel
            bg = "sel" if chosen or row["id"] in picked else ""
            status = self.display_status(row)
            self.hit[y] = row["id"]
            self.put(y, 0, " " * w, T("fg", bg))
            if chosen or row["id"] in picked:
                self.put(y, 0, "▎", T("cyan", bg))
            elif row["id"] == self.current:
                self.put(y, 0, "▎", T("blue", bg))
            if part == 0:
                self.put(y, 1, str(number) if number < 10 else " ", T("faint", bg))
                bullet, attr = self.bullet(row, bg)
                self.put(y, 3 + indent, bullet, attr)
                title_room = w - 7 - indent - (2 if row["id"] == self.current else 0)
                self.put(y, 5 + indent, render.clip(row["title"], title_room, True),
                         T("soft" if status == "closed" else "fg", bg) | (B if chosen or status in ("done", "waiting") else 0))
                if row["id"] == self.current:
                    self.put(y, w - 3, "‹", T("blue", bg) | B)
            else:
                # Reserve status space first; long account names cannot hide it.
                word = navigation.STATUS[status]
                right = w - render.width(word) - 2
                who = row["project"] if self.activity else self.row_agent(row)
                # text typed and left unsent in a chat you are not looking at
                typed = (row["id"] != self.current and status != "closed"
                         and row["id"] in (self.draft | self.rdraft))
                left = right - (8 if typed else 0)
                self.put(y, 5 + indent, render.clip(who, left - 6 - indent, True), T("soft", bg))
                if typed and left > 5 + indent:
                    self.put(y, left, "✎ draft", T("magenta", bg))
                self.put(y, max(5 + indent, right), word, T(navigation.COLOUR[status], bg))
        if len(lines) > room and room > 1:
            thumb = max(1, room * room // len(lines))
            offset = round((room - thumb) * self.scroll / max(1, len(lines) - room))
            for y in range(top + offset, top + offset + thumb):
                self.put(y, w - 1, "│", T("blue"))
        if not self.view:
            self.put(top + 1, 2, "No matching chats" if self.filter or self.project else "Your workspace is ready", T("fg") | B)
            self.put(top + 3, 2, "n  Start a chat", T("blue"))
            self.put(top + 4, 2, "R  Connect a machine", T("soft"))

    def draw_footer(self):
        T, B, h, w = theme.c, curses.A_BOLD, self.frame.h, self.frame.w
        row = self.row()
        self.rule(h - 6, "selection")
        if row:
            agent = self.row_agent(row)
            account = row["account"]
            label = agent if account in (agent, "-", "terminal", "") else f"{agent} · {account}"
            self.put(h - 5, 2, render.clip(label, w - 4, True), T("blue"))
            path = row["cwd"]
            if render.width(path) > w - 4:
                # Preserve the useful end of deep paths, by terminal cell width.
                while path and render.width(path) > w - 5:
                    path = path[1:]
                path = "…" + path
            self.put(h - 4, 2, path, T("soft"))
        elif isinstance(self.sel, tuple):
            label = self.sel[1] if self.sel[0] == "machine" else f"{self.sel[1]}:{self.sel[2]}"
            self.put(h - 5, 2, render.clip(label, w - 4, True), T("cyan"))
            self.put(h - 4, 2, "enter  expand" if self.sel in self.folded else "enter  fold", T("soft"))
        else:
            self.put(h - 5, 2, "Choose a chat to see its context", T("soft"))
        self.hints(h - 3, [("n", "new"), ("f", "find"), (":", "commands")])
        if self.vanchor:
            self.hints(h - 2, [("d", "close"), ("m", "move"), ("esc", "cancel")])
        elif time.time() < self.msg_until:
            self.put(h - 2, 1, render.clip(self.msg, w - 2, True), T("yellow"))
        elif self.attachment_job:
            self.put(h - 2, 1, f"{SPIN[self.tick % len(SPIN)]} attaching image…", T("cyan"))
        elif self.filter:
            self.put(h - 2, 1, render.clip("/ " + self.filter, w - 2, True), T("cyan"))
        elif self.history:
            self.put(h - 2, 1, "H  Hide closed chats", T("soft"))
        elif row and row.get("flags"):
            self.put(h - 2, 1, render.clip(self.flag_text(row["flags"]), w - 2, True), T("cyan"))
        else:
            self.hints(h - 2, [("]", "needs you"), ("!", "view"), ("?", "help")])
        mode = "VISUAL" if self.vanchor else "FILTER" if self.filter else "BROWSE"
        if self.mode != "list":
            mode = self.mode.upper()
        self.put(h - 1, 0, " " * w, T("soft", "bar"))
        x = self.put(h - 1, 0, f" {mode} ", T("ink", "badge") | B)
        visible = self.visible_rows()
        position = next((i for i, r in enumerate(visible, 1) if r["id"] == self.sel), 0)
        counter = f"{position}/{len(visible)}" if row else f"{len(visible)} shown"
        host = (row["host"] or "local") if row else self.sel[1] if isinstance(self.sel, tuple) else "local"
        self.put(h - 1, x + 1, render.clip(host, w - x - len(counter) - 3, True), T("soft", "bar"))
        self.put(h - 1, w - len(counter) - 1, counter, T("blue", "bar"))

    def draw(self):
        self.frame.begin()
        h, w = self.frame.h, self.frame.w
        self.draw_header()
        if h < 13 or w < 22:
            self.hit = {}
            self.put(4, 1, "Enlarge the panel", theme.c("yellow"))
            self.frame.flush()
            return
        self.draw_list(4, h - 10)
        self.draw_footer()
        if self.mode == "help":
            for y, line in enumerate(HELP.format(lead=self.cfg["leader"]).splitlines(), 4):
                if y >= h - 2:
                    break
                self.put(y, 0, " " * w)
                self.put(y, 1, line, theme.c("soft"))
        elif self.mode == "menu":
            room = max(1, h - 8)
            start = render.viewport(0, self.menu_i, len(self.menu), room, 1)
            y0 = max(4, h - 4 - min(room, len(self.menu)))
            for y in range(y0 - 1, h - 1):
                self.put(y, 0, " " * w, theme.c("fg", "float"))
            self.put(y0 - 1, 1, self.prompt, theme.c("blue", "float"))
            for j, item in enumerate(self.menu[start:start + room], start):
                bg = "fsel" if j == self.menu_i else "float"
                self.put(y0 + j - start, 0, " " * w, theme.c("fg", bg))
                self.put(y0 + j - start, 2, f"{j + 1} {item}", theme.c("fg", bg))
            self.hints(h - 2, [("enter", "pick"), ("esc", "cancel")])
        elif self.mode in ("input", "confirm"):
            self.put(h - 2, 0, " " * w)
            x = self.put(h - 2, 1, self.prompt, theme.c("cyan"))
            if self.mode == "input":
                self.put(h - 2, x, render.clip(self.buf + "▏", w - x - 1), theme.c("fg"))
        self.frame.flush()

    def loop(self):
        self.scr.timeout(120)
        while True:
            try:
                k = self.scr.get_wch()
            except curses.error:
                k = None
            if k == curses.KEY_RESIZE:
                self.frame.invalidate()
                k = None
            if k is not None:
                self.last_key = time.time()
                self.key(k)
                self.tick = int(time.time() * 8)
                self.draw()
            self.poll_attachment()
            # refresh once a second, but not in the middle of a burst of keys
            if (time.time() - self.last_poll > 1
                    and time.time() - self.last_key > 0.25):
                self.poll()
            self.tick = int(time.time() * 8)
            self.draw()


def run(project, account, open_id):
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")

    def go(scr):
        curses.curs_set(0)
        render.setup(scr)
        curses.mouseinterval(0)
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
        theme.setup()
        Sidebar(scr, project, account, open_id).loop()

    try:
        curses.wrapper(go)
    except SystemExit:
        raise
    except KeyboardInterrupt:
        return 1
    except Exception:
        import traceback
        store.log(traceback.format_exc())
        return 1
    return 0
