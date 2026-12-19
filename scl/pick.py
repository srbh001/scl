"""Folder picker shown in a centred popup: type to filter, enter to go in."""
import curses
import locale
import os

from . import remote, store


def lsdir(path):
    """(absolute path, [(name, is_git_repo)]) for the folders inside `path`."""
    p = os.path.abspath(os.path.expanduser(path or "~"))
    out = []
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    if e.is_dir():
                        out.append((e.name, os.path.exists(os.path.join(e.path, ".git"))))
                except OSError:
                    pass
    except OSError:
        pass
    return p, sorted(out, key=lambda x: x[0].lower())


def listing(host, path):
    if not host:
        return lsdir(path)
    rc, out, _ = remote.run(host, ["lsdir", path])
    lines = [store.clean(x) for x in out.splitlines()[:2000]]
    if rc or not lines or not lines[0].startswith("/"):
        return None, []
    dirs = []
    for line in lines[1:]:
        flag, _, name = line.partition(" ")
        if name and "/" not in name:
            dirs.append((name, flag == "g"))
    return lines[0], dirs


class Picker:
    def __init__(self, scr, host, start, title):
        self.scr, self.host, self.title = scr, host, title
        self.path, self.dirs = "/", []
        self.filter, self.sel, self.err = "", 0, ""
        self.go(start)

    def go(self, path):
        p, dirs = listing(self.host, path)
        if p is None:
            self.err = "cannot read that folder"
            return
        self.path, self.dirs, self.filter, self.sel, self.err = p, dirs, "", 0, ""

    def items(self):
        f = self.filter.lower()
        ds = [d for d in self.dirs
              if f in d[0].lower() and (f.startswith(".") or not d[0].startswith("."))]
        ds.sort(key=lambda d: not d[0].lower().startswith(f))
        return ds

    def draw(self):
        scr = self.scr
        scr.erase()
        h, w = scr.getmaxyx()
        dim, hi = curses.color_pair(1), curses.color_pair(2) | curses.A_BOLD
        where = f" on {self.host}" if self.host else ""
        scr.addnstr(0, 1, f"{self.title}{where}", w - 2, curses.A_BOLD)
        base = self.path.rstrip("/") + "/"
        line = base + self.filter
        scr.addnstr(1, 1, line[-(w - 4):] + "▏", w - 2, hi)
        scr.addnstr(2, 0, "─" * w, w, dim)
        items = self.items()
        rows = [("use this folder", None)] + [(n + "/", g) for n, g in items]
        self.sel = max(0, min(self.sel, len(rows) - 1))
        room = h - 5
        start = max(0, min(self.sel - room // 2, len(rows) - room))
        for y, (name, git) in enumerate(rows[start:start + room]):
            i = start + y
            attr = curses.A_REVERSE if i == self.sel else 0
            mark = "✓ " if i == 0 else "  "
            scr.addnstr(3 + y, 1, f"{mark}{name}".ljust(w - 2), w - 2,
                        attr | (curses.A_BOLD if i == 0 else 0))
            if git:
                scr.addnstr(3 + y, max(2, w - 6), "git", 3, attr or dim)
        hint = self.err or "type to filter · ↑↓ · enter open/choose · ⌫ up · esc cancel"
        scr.addnstr(h - 1, 1, hint, w - 2, curses.color_pair(3) if self.err else dim)
        scr.refresh()

    def run(self):
        while True:
            self.draw()
            try:
                k = self.scr.get_wch()
            except curses.error:
                continue
            except KeyboardInterrupt:
                return None
            items = self.items()
            if k == "\x1b":
                return None
            if k in ("\n", "\r", curses.KEY_ENTER):
                if self.sel == 0:
                    return self.path
                self.go(os.path.join(self.path, items[self.sel - 1][0]))
            elif k in ("\t", curses.KEY_RIGHT, "/"):
                if items and (self.filter or self.sel):
                    self.go(os.path.join(self.path, items[max(0, self.sel - 1)][0]))
            elif k in (curses.KEY_DOWN, "\x0e"):
                self.sel += 1
            elif k in (curses.KEY_UP, "\x10"):
                self.sel -= 1
            elif k in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                if self.filter:
                    self.filter = self.filter[:-1]
                    self.sel = 1 if self.filter and self.items() else 0
                else:
                    self.go(os.path.dirname(self.path.rstrip("/")) or "/")
            elif k in (curses.KEY_LEFT,):
                self.go(os.path.dirname(self.path.rstrip("/")) or "/")
            elif k == "\x15":
                self.filter, self.sel = "", 0
            elif k == "~" and not self.filter:
                self.go("~")
            elif isinstance(k, str) and k.isprintable():
                self.filter += k
                self.sel = 1 if self.items() else 0


def run(host, start, title, out):
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    result = None

    def go(scr):
        nonlocal result
        curses.curs_set(0)
        curses.use_default_colors()
        grey = 244 if curses.COLORS >= 256 else curses.COLOR_WHITE
        for i, c in enumerate((grey, curses.COLOR_CYAN, curses.COLOR_RED), 1):
            curses.init_pair(i, c, -1)
        result = Picker(scr, host, start, title).run()

    try:
        curses.wrapper(go)
    finally:
        with open(out, "w") as f:  # always answer, so the panel stops waiting
            f.write(result or "")
    return 0
