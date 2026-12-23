"""Centred popups: text input, menu, yes/no, help text and the folder picker.

Each runs as `scl _popup` inside a tmux popup and writes its answer to a file:
"ok\\n<value>" or "cancel".
"""
import curses
import json
import locale
import os
from pathlib import Path

from . import navigation, remote, render, store, theme

ENTER = ("\n", "\r", curses.KEY_ENTER)
BACK = (curses.KEY_BACKSPACE, "\x7f", "\b")


def lsdir(path):
    """(absolute path, [(name, is_git_repo)], listable) for a folder.

    The path is None if it is not a folder. A folder you may enter but not
    list (no read permission) comes back with listable False.
    """
    p = os.path.abspath(os.path.expanduser(path or "~"))
    if not os.path.isdir(p):
        return None, [], False
    out, ok = [], True
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    if e.is_dir():
                        out.append((e.name, os.path.exists(os.path.join(e.path, ".git"))))
                except OSError:
                    pass
    except OSError:
        ok = False
    return p, sorted(out, key=lambda x: x[0].lower()), ok


def listing(host, path):
    if not host:
        return lsdir(path)
    rc, out, _ = remote.run(host, ["lsdir", path])
    lines = [store.clean(x) for x in out.splitlines()[:2000]]
    if rc or not lines or not lines[0].startswith("/"):
        return None, [], False
    dirs, ok = [], True
    for line in lines[1:]:
        flag, _, name = line.partition(" ")
        if flag == "!":
            ok = False
        elif name and "/" not in name:
            dirs.append((name, flag == "g"))
    return lines[0], dirs, ok


class Box:
    """A float with a rounded border, a title in the top edge and key hints
    in the bottom edge. `border=False` when tmux already draws a frame."""

    def __init__(self, scr, title, hint, border):
        self.scr, self.title, self.hint, self.border = scr, title, hint, border
        self.canvas = render.Frame(scr)

    def put(self, y, x, s, attr):
        return self.canvas.put(y, x, s, attr)

    def paint(self):
        self.canvas.flush()

    def frame(self):
        """Draw the surround; returns (top, left, height, width) of the inside."""
        scr = self.scr
        h, w = scr.getmaxyx()
        scr.bkgd(" ", theme.c("fg", "float"))
        self.canvas.begin()
        edge, title = theme.c("faint", "float"), theme.c("blue", "float") | curses.A_BOLD
        t = f" {self.title} "[:max(0, w - 6)]
        hint = f" {self.hint} "[:max(0, w - 6)]
        if self.border:
            self.put(0, 0, "╭" + "─" * (w - 2) + "╮", edge)
            for y in range(1, h - 1):
                self.put(y, 0, "│", edge)
                self.put(y, w - 1, "│", edge)
            self.put(h - 1, 0, "╰" + "─" * (w - 2), edge)
            self.put(h - 1, w - 1, "╯", edge)
            self.put(0, 3, t, title)
            self.put(h - 1, max(2, w - len(hint) - 3), hint, theme.c("faint", "float"))
            return 1, 2, h - 2, w - 4
        self.put(0, max(0, (w - len(t)) // 2), t, title)
        self.put(h - 1, max(0, w - len(hint) - 1), hint, theme.c("faint", "float"))
        return 1, 1, h - 2, w - 2

    def key(self):
        while True:
            try:
                return self.scr.get_wch()
            except curses.error:
                continue
            except KeyboardInterrupt:
                return "\x1b"


def _word_left(buf, pos):
    while pos and buf[pos - 1] == " ":
        pos -= 1
    while pos and buf[pos - 1] != " ":
        pos -= 1
    return pos


def _word_right(buf, pos):
    while pos < len(buf) and buf[pos] == " ":
        pos += 1
    while pos < len(buf) and buf[pos] != " ":
        pos += 1
    return pos


def edit(buf, pos, k):
    """One key of line editing. Returns the new (text, cursor)."""
    pos = max(0, min(pos, len(buf)))
    name = b""
    if isinstance(k, int):
        try:
            name = curses.keyname(k)
        except (curses.error, ValueError):
            pass
    if k in (curses.KEY_LEFT, "\x02"):
        pos = max(0, pos - 1)
    elif k in (curses.KEY_RIGHT, "\x06"):
        pos = min(len(buf), pos + 1)
    elif k in (curses.KEY_HOME, "\x01", curses.KEY_UP):
        pos = 0
    elif k in (curses.KEY_END, "\x05", curses.KEY_DOWN):
        pos = len(buf)
    elif name in (b"kLFT5", b"kLFT3", b"kLFT4"):  # ctrl/alt + left: a word back
        pos = _word_left(buf, pos)
    elif name in (b"kRIT5", b"kRIT3", b"kRIT4"):
        pos = _word_right(buf, pos)
    elif k in BACK:
        buf, pos = buf[:max(0, pos - 1)] + buf[pos:], max(0, pos - 1)
    elif k in (curses.KEY_DC, "\x04"):
        buf = buf[:pos] + buf[pos + 1:]
    elif k == "\x15":  # ctrl-u: everything before the cursor
        buf, pos = buf[pos:], 0
    elif k == "\x0b":  # ctrl-k: everything after it
        buf = buf[:pos]
    elif k == "\x17":  # ctrl-w: the word before the cursor
        at = _word_left(buf, pos)
        buf, pos = buf[:at] + buf[pos:], at
    elif isinstance(k, str) and k.isprintable():
        buf, pos = buf[:pos] + k + buf[pos:], pos + len(k)
    return buf, pos


def shown(buf, pos, room):
    """The text with a cursor mark in it, cut to `room` cells around the
    cursor when it is too long."""
    text = buf[:pos] + "▏" + buf[pos:]
    start = 0
    while render.width(text[start:pos + 1]) > room and start < pos:
        start += 1
    return render.clip(text[start:], room)


class Input(Box):
    def run(self, initial):
        buf, pos = initial, len(initial)
        while True:
            y, x, h, w = self.frame()
            row = y + (h - 1) // 2
            self.put(row, x, "❯", theme.c("cyan", "float") | curses.A_BOLD)
            self.put(row, x + 2, shown(buf, pos, w - 3), theme.c("fg", "float"))
            self.paint()
            k = self.key()
            if k == "\x1b":
                return None
            if k in ENTER:
                return buf
            buf, pos = edit(buf, pos, k)


class Menu(Box):
    """Pick from a list. An item may be "label\\tnote\\ttag": the note is
    drawn dim beside the label, and tag "all" highlights the label. With
    `multi`, space ticks several and the answer is JSON: what was ticked and
    where the cursor was."""

    def run(self, items, i, multi=False):
        if not items:
            return None
        i = max(0, min(i, len(items) - 1))
        marked = set()
        while True:
            y, x, h, w = self.frame()
            start = max(0, min(i - h // 2, len(items) - h))
            for n, item in enumerate(items[start:start + h]):
                j = start + n
                label, note, tag = (item.split("\t") + ["", ""])[:3]
                bg = "fsel" if j == i else "float"
                self.put(y + n, x - 1, " " * (w + 2), theme.c("fg", bg))
                self.put(y + n, x, f"{j + 1}" if j < 9 else " ", theme.c("blue", bg))
                col = x + 2
                if multi:
                    self.put(y + n, col, "✓" if j in marked else "·",
                             theme.c("green" if j in marked else "faint", bg))
                    col += 2
                self.put(y + n, col, render.clip(label, w - col + x, True),
                         theme.c("cyan" if tag == "all" else "fg", bg)
                         | (curses.A_BOLD if j == i or tag == "all" else 0))
                at = col + max(render.width(label) + 2, 9)
                if note and at < x + w - 4:
                    self.put(y + n, at, render.clip(note, x + w - at, True), theme.c("soft", bg))
            self.paint()
            k = self.key()
            pick = None
            if k in ("\x1b", "q"):
                return None
            if k in ENTER or k == "l":
                pick = i
            elif k in ("j", curses.KEY_DOWN, "\x0e"):
                i = (i + 1) % len(items)
            elif k in ("k", curses.KEY_UP, "\x10"):
                i = (i - 1) % len(items)
            elif k == " " and multi:
                marked ^= {i}
                i = min(i + 1, len(items) - 1)
            elif isinstance(k, str) and k.isdigit() and 1 <= int(k) <= len(items):
                pick = int(k) - 1
                marked = set()   # a number means: just this one
            if pick is not None:
                if multi:
                    return json.dumps({"marked": sorted(marked), "current": pick})
                return items[pick]


class Search(Box):
    """Type to find a chat or action; only Enter commits a selection."""
    def run(self, items):
        query, index = "", 0
        while True:
            found = navigation.search(items, query)
            index = max(0, min(index, len(found) - 1))
            y, x, h, w = self.frame()
            count = f"{len(found)}/{len(items)}"
            self.put(y, x - 1, " " * (w + 2), theme.c("fg", "bar"))
            self.put(y, x, "/", theme.c("cyan", "bar") | curses.A_BOLD)
            prompt = query + "▏" if query else "Type to search…"
            self.put(y, x + 2, render.clip(prompt, w - len(count) - 4, True),
                     theme.c("fg" if query else "soft", "bar"))
            self.put(y, x + w - len(count), count, theme.c("soft", "bar"))
            self.put(y + 1, x, "─" * w, theme.c("faint", "float"))
            # Compact result rows; context belongs to the selected item's
            # inspector, not a repeated paragraph below every command.
            inspect = h >= 9
            room = max(1, h - (6 if inspect else 2))
            start = render.viewport(getattr(self, "scroll", 0), index, len(found), room, 1)
            self.scroll = start
            for n, item in enumerate(found[start:start + room]):
                line, selected = y + 2 + n, start + n == index
                bg = "fsel" if selected else "float"
                self.put(line, x - 1, " " * (w + 2), theme.c("fg", bg))
                self.put(line, x - 1, "▎" if selected else " ", theme.c("cyan", bg))
                status = item.get("status", "")
                glyph = {"working": "◌", "waiting": "?", "done": "●", "limit": "!",
                         "offline": "×", "idle": "○"}.get(status, " ")
                self.put(line, x, glyph, theme.c(navigation.COLOUR.get(status, "blue"), bg))
                key_hint = item.get("key", "")
                label = render.clip(item["label"], w - render.width(key_hint) - 5, True)
                attr = theme.c("fg", bg) | (curses.A_BOLD if selected else 0)
                self.put(line, x + 2, label, attr)
                folded = label.casefold()
                for word in query.casefold().split():
                    at = folded.find(word)
                    # Casefold may expand characters. Only overlay highlights
                    # when indices still correspond to the original label.
                    if at >= 0 and len(folded) == len(label):
                        self.put(line, x + 2 + render.width(label[:at]), label[at:at + len(word)],
                                 theme.c("cyan", bg) | curses.A_BOLD)
                self.put(line, x + w - render.width(key_hint) - 1, key_hint, theme.c("blue", bg))
            if not found:
                self.put(y + 3, x + 2, "No matches — try fewer words", theme.c("soft", "float"))
            if inspect:
                self.put(y + h - 4, x, "─" * w, theme.c("faint", "float"))
                if found:
                    item = found[index]
                    self.put(y + h - 3, x + 1, render.clip(item["label"], w - 2, True),
                             theme.c("blue", "float") | curses.A_BOLD)
                    self.put(y + h - 2, x + 1, render.clip(item.get("detail", ""), w - 2, True),
                             theme.c("soft", "float"))
            self.paint()
            key = self.key()
            if key == "\x1b":
                return None
            if key in ENTER and found:
                return found[index]["id"]
            if key in (curses.KEY_DOWN, "\x0e") and found:
                index = (index + 1) % len(found)
            elif key in (curses.KEY_UP, "\x10") and found:
                index = (index - 1) % len(found)
            elif key in BACK:
                query, index = query[:-1], 0
            elif key == "\x15":
                query, index = "", 0
            elif key == "\x17":
                query, index = query.rstrip().rpartition(" ")[0], 0
            elif isinstance(key, str) and key.isprintable():
                query, index = query + key, 0


class Confirm(Box):
    def run(self, message):
        while True:
            y, x, h, w = self.frame()
            row = y + (h - 1) // 2
            self.put(row, x, message[:w], theme.c("yellow", "float") | curses.A_BOLD)
            self.paint()
            k = self.key()
            if k in ("y", "Y"):
                return "yes"
            if k in ("n", "N", "q", "\x1b") or k in ENTER:
                return None


class Text(Box):
    def run(self, text):
        lines, top = text.splitlines(), 0
        while True:
            y, x, h, w = self.frame()
            for n, line in enumerate(lines[top:top + h]):
                head = not line.startswith("  ")
                key, _, rest = line.strip().partition("  ")
                if line.startswith(" " * 8):  # a description that runs on
                    key, rest = "", line
                if head:
                    self.put(y + n, x, line.strip()[:w],
                             theme.c("blue", "float") | curses.A_BOLD)
                else:
                    self.put(y + n, x + 1, key[:w - 1], theme.c("blue", "float"))
                    self.put(y + n, x + 14, rest.strip()[:max(0, w - 14)],
                             theme.c("fg", "float"))
            self.paint()
            k = self.key()
            if k in ("j", curses.KEY_DOWN) and top + h < len(lines):
                top += 1
            elif k in ("k", curses.KEY_UP) and top:
                top -= 1
            elif k not in ("j", "k", curses.KEY_DOWN, curses.KEY_UP, curses.KEY_RESIZE):
                return None


class Folder(Box):
    def run(self, host, start):
        self.host = host
        self.path, self.dirs, self.filter, self.sel, self.err = "/", [], "", 0, ""
        self.listable = True
        self.go(start)
        if self.err:  # the starting folder is gone: begin at home
            self.go("~")
        while True:
            self.draw()
            k = self.key()
            items = self.items()
            if k == "\x1b":
                return None
            if k in ENTER:
                if self.sel > 0:
                    self.go(os.path.join(self.path, items[self.sel - 1][0]))
                elif self.filter:  # nothing listed matches: try the typed name
                    self.go(os.path.join(self.path, self.filter))
                else:
                    return self.path
            elif k in ("\t", curses.KEY_RIGHT, "/"):
                names = [n for n, _ in items]
                if self.filter and (self.filter in names or not names):
                    self.go(os.path.join(self.path, self.filter))
                elif items and (self.filter or self.sel):
                    self.go(os.path.join(self.path, items[max(0, self.sel - 1)][0]))
            elif k in (curses.KEY_DOWN, "\x0e"):
                self.sel += 1
            elif k in (curses.KEY_UP, "\x10"):
                self.sel -= 1
            elif k in BACK:
                if self.filter:
                    self.filter = self.filter[:-1]
                    self.sel = 1 if self.filter and self.items() else 0
                else:
                    self.go(os.path.dirname(self.path.rstrip("/")) or "/")
            elif k == curses.KEY_LEFT:
                self.go(os.path.dirname(self.path.rstrip("/")) or "/")
            elif k == "\x15":
                self.filter, self.sel = "", 0
            elif k == "~" and not self.filter:
                self.go("~")
            elif isinstance(k, str) and k.isprintable():
                self.filter += k
                self.sel, self.err = (1 if self.items() else 0), ""

    def go(self, path):
        p, dirs, ok = listing(self.host, path)
        if p is None:
            self.err = f"no folder {path}"
            return
        self.path, self.dirs, self.filter, self.sel, self.err = p, dirs, "", 0, ""
        self.listable = ok

    def items(self):
        f = self.filter.lower()
        ds = [d for d in self.dirs
              if f in d[0].lower() and (f.startswith(".") or not d[0].startswith("."))]
        ds.sort(key=lambda d: not d[0].lower().startswith(f))
        return ds

    def draw(self):
        y, x, h, w = self.frame()
        base = self.path.rstrip("/") + "/"
        shown = (base + self.filter)[-(w - 4):]
        cut = max(0, len(shown) - len(self.filter))
        self.put(y, x, "❯", theme.c("cyan", "float") | curses.A_BOLD)
        self.put(y, x + 2, shown[:cut], theme.c("soft", "float"))
        self.put(y, x + 2 + cut, shown[cut:] + "▏", theme.c("fg", "float") | curses.A_BOLD)
        self.put(y + 1, x - 1, "─" * (w + 2), theme.c("faint", "float"))
        rows = [("use this folder", None)] + [(n + "/", g) for n, g in self.items()]
        self.sel = max(0, min(self.sel, len(rows) - 1))
        room = h - 2
        start = max(0, min(self.sel - room // 2, len(rows) - room))
        for n, (name, git) in enumerate(rows[start:start + room]):
            i = start + n
            bg = "fsel" if i == self.sel else "float"
            self.put(y + 2 + n, x - 1, " " * (w + 2), theme.c("fg", bg))
            if i == 0:
                self.put(y + 2 + n, x, "✓ " + name,
                         theme.c("green", bg) | curses.A_BOLD)
            else:
                self.put(y + 2 + n, x + 2, name[:w - 8], theme.c("blue" if git else "fg", bg))
                if git:
                    self.put(y + 2 + n, x + w - 4, "git", theme.c("soft", bg))
        if not self.listable and len(rows) == 1:
            self.put(y + 4, x + 2, "you may not list this folder"[:w - 2],
                     theme.c("yellow", "float"))
            self.put(y + 5, x + 2, "type the next folder's name, then enter"[:w - 2],
                     theme.c("soft", "float"))
        if self.err:
            self.put(y + h - 1, x, self.err[-w:], theme.c("red", "float"))
        self.paint()


HINTS = {"input": "enter ok · esc cancel", "menu": "↑↓ · enter pick · esc cancel",
         "search": "type to search · ↑↓ choose · enter open · esc cancel",
         "multi": "space tick several · enter start · esc cancel",
         "confirm": "y yes · n no", "text": "any key closes",
         "folder": "type to filter · enter open/choose · ⌫ up · esc cancel"}


def run(a):
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    result = None

    def go(scr):
        nonlocal result
        curses.curs_set(0)
        render.setup(scr)
        theme.setup()
        args = (scr, a.title, a.hint or HINTS[a.kind], a.border == "1")
        items = (json.loads(Path(a.items_file).read_text() if a.items_file else a.items)
                 if a.kind in ("menu", "multi", "search") else [])
        if a.kind == "input":
            result = Input(*args).run(a.initial)
        elif a.kind in ("menu", "multi"):
            result = Menu(*args).run(items, int(a.initial or 0),
                                     a.kind == "multi")
        elif a.kind == "search":
            result = Search(*args).run(items)
        elif a.kind == "confirm":
            result = Confirm(*args).run(a.initial)
        elif a.kind == "text":
            result = Text(*args).run(a.initial)
        else:
            where = f"{a.title} on {a.host}" if a.host else a.title
            result = Folder(scr, where, args[2], args[3]).run(a.host, a.initial)

    try:
        curses.wrapper(go)
    finally:
        with open(a.out, "w") as f:  # always answer, so the panel stops waiting
            f.write("cancel" if result is None else "ok\n" + result)
    return 0
