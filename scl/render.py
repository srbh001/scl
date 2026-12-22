"""Cell-aware layout and small, differential curses frames."""
import curses
import unicodedata


def cells(text):
    for char in str(text):
        category = unicodedata.category(char)
        if category.startswith("C"):
            continue
        yield char, 0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in "WF" else 1


def width(text):
    return sum(size for _, size in cells(text))


def clip(text, room, ellipsis=False):
    room = max(0, room)
    source = list(cells(text))
    cut = ellipsis and sum(size for _, size in source) > room and room > 0
    left, out = room - int(cut), []
    for char, size in source:
        if size > left:
            break
        if out or size:
            out.append(char)
        left -= size
    return "".join(out) + ("…" if cut else "")


def viewport(start, selected, total, room, span=2):
    """Scroll only at an edge, keeping the selected row's details visible."""
    room = max(1, room)
    start = min(max(0, start), max(0, total - room))
    if selected < start:
        start = selected
    elif selected + min(span, room) > start + room:
        start = selected + min(span, room) - room
    return max(0, min(start, max(0, total - room)))


class Frame:
    def __init__(self, screen):
        self.screen = screen
        self.previous = None

    def begin(self):
        self.h, self.w = self.screen.getmaxyx()
        self.rows = [[] for _ in range(self.h)]

    def put(self, y, x, text, attr=0):
        text = clip(text, self.w - x)
        if 0 <= y < self.h and 0 <= x < self.w and text:
            self.rows[y].append((x, text, attr))
        return x + width(text)

    def invalidate(self):
        self.previous = None

    def flush(self):
        state = (self.w, self.h, self.rows)
        old = self.previous[2] if self.previous and self.previous[:2] == state[:2] else None
        changed = False
        for y, row in enumerate(self.rows):
            if old is not None and old[y] == row:
                continue
            changed = True
            self.screen.move(y, 0)
            self.screen.clrtoeol()
            for x, text, attr in row:
                try:
                    self.screen.addstr(y, x, text, attr)
                except curses.error:
                    pass  # curses reports an error after filling bottom-right
        if changed:
            self.screen.refresh()
        self.previous = state
