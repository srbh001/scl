"""Colours for the panel and its popups (a Tokyo Night-like palette)."""
import curses

# name -> (256-colour index, 8-colour fallback)
FG = {
    "fg": (189, curses.COLOR_WHITE),       # main text
    "soft": (103, curses.COLOR_WHITE),     # detail lines
    "faint": (60, curses.COLOR_WHITE),     # rules, borders, hints
    "blue": (111, curses.COLOR_BLUE),
    "cyan": (117, curses.COLOR_CYAN),
    "green": (149, curses.COLOR_GREEN),
    "yellow": (179, curses.COLOR_YELLOW),
    "red": (204, curses.COLOR_RED),
    "magenta": (141, curses.COLOR_MAGENTA),
}
BG = {"": -1, "sel": 236, "float": 235, "fsel": 238}
_rich = False
_pairs = {}


def setup():
    """Call once after curses starts."""
    global _rich
    curses.use_default_colors()
    _rich = curses.COLORS >= 256
    n = 1
    for bname, bg in BG.items():
        for fname, (c256, c8) in FG.items():
            try:
                curses.init_pair(n, c256 if _rich else c8, bg if _rich else -1)
            except curses.error:
                pass
            _pairs[fname, bname] = n
            n += 1


def c(name, bg=""):
    """Attribute for a foreground colour on one of the backgrounds."""
    attr = curses.color_pair(_pairs.get((name, bg), 0))
    if not _rich and bg in ("sel", "fsel"):
        attr |= curses.A_REVERSE
    return attr
