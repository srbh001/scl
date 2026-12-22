"""Panel colours drawn from the terminal's palette, tuned for Tokyo Night."""
import curses

# Use themed ANSI slots instead of fixed xterm colours: a Tokyo Night terminal
# supplies its own blue/cyan accents and blue-grey neutrals. -1 keeps the
# user's foreground/background, including terminal transparency.
# name -> (16-colour index, 8-colour fallback)
FG = {
    "fg": (-1, -1),                       # terminal foreground
    "soft": (7, curses.COLOR_WHITE),      # detail lines
    "faint": (8, curses.COLOR_WHITE),     # rules, borders, hints
    "blue": (4, curses.COLOR_BLUE),
    "cyan": (6, curses.COLOR_CYAN),
    "green": (2, curses.COLOR_GREEN),
    "yellow": (3, curses.COLOR_YELLOW),
    "red": (1, curses.COLOR_RED),
    "ink": (0, curses.COLOR_BLACK),
}
BG = {"": -1, "sel": 8, "float": 0, "fsel": 8, "bar": 0, "badge": 4}
# Quiet neutral surfaces on 256-colour terminals. Accents still come from the
# user's Tokyo Night ANSI palette; no terminal colour slots are redefined.
SURFACES = {"sel": 236, "float": 234, "fsel": 236, "bar": 234}
_rich = False
_pairs = {}


def setup():
    """Call once after curses starts."""
    global _rich
    curses.use_default_colors()
    _rich = curses.COLORS >= 16
    _pairs.clear()
    n = 1
    for bname, bg in BG.items():
        for fname, (c16, c8) in FG.items():
            try:
                surface = SURFACES.get(bname, bg) if curses.COLORS >= 256 else bg
                curses.init_pair(n, c16 if _rich else c8, surface if _rich else -1)
            except curses.error:
                pass
            _pairs[fname, bname] = n
            n += 1


def c(name, bg=""):
    """Attribute for a foreground colour on one of the backgrounds."""
    if name == "faint" and bg in ("sel", "fsel"):
        name = "soft"  # keep idle bullets and separators visible on selection
    attr = curses.color_pair(_pairs.get((name, bg), 0))
    if not _rich and bg in ("sel", "fsel"):
        attr |= curses.A_REVERSE
    return attr
