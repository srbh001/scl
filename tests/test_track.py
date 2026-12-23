"""Reading state off agent screens: python3 -m unittest discover tests

The files in tests/screens are what the agents really drew (Claude Code
2.1.353, Codex 0.170), except prose_not_a_question.txt and limit.txt, which
are written by hand, and codex_*_tall.txt and agy_*.txt, which keep the layout Codex 0.179 and AGY 1.6
draws (busy line above a tip, the composer and a wrapped model line) with
the chat text replaced. When an agent changes its UI and a bullet stops working,
save the new screen there (tmux capture-pane -p) and add it below.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scl import track  # noqa: E402

SCREENS = Path(__file__).parent / "screens"
EXPECT = {
    "claude_trust": "waiting",
    "claude_idle": None,
    "claude_working": "working",
    "claude_permission": "waiting",
    "claude_permission_cursor2": "waiting",   # cursor moved off "1. Yes"
    "claude_question": "waiting",
    "claude_question_review": "waiting",      # the "Submit answers" step
    "codex_hooks_review": "waiting",
    "codex_working": "working",
    "codex_idle": None,
    "codex_working_tall": "working",   # busy line 8+ lines up (Codex 0.179)
    "codex_idle_tall": None,           # finished; prose says "esc to interrupt"
    "agy_working": "working",          # braille spinner line, 14 lines up (AGY 1.6)
    "agy_idle": None,
    "prose_not_a_question": None,
    "limit": None,
}


def bottom(name):
    """The screen as scl captures it: non-empty lines, the last 30."""
    lines = (SCREENS / f"{name}.txt").read_text().splitlines()
    return "\n".join([l for l in lines if l.strip()][-30:])


class Screens(unittest.TestCase):
    def test_every_screen_is_listed(self):
        self.assertEqual({p.stem for p in SCREENS.glob("*.txt")}, set(EXPECT))

    def test_state(self):
        for name, want in EXPECT.items():
            with self.subTest(name):
                self.assertEqual(track.seen(bottom(name)), want)

    def test_limit(self):
        for name in EXPECT:
            with self.subTest(name):
                self.assertEqual(track.limit(bottom(name)), name == "limit")

    def test_drafts(self):
        # tests/drafts: real screens with their colour codes. Typed text is
        # plain; the hint in an empty prompt is dim.
        want = {"claude_hint": False, "claude_typed": True, "claude_sent_empty": False,
                "claude_sent_typed": True, "codex_hint": False, "codex_typed": True,
                "codex_cleared": False,
                "claude_spaces": False,   # only spaces typed
                "codex_spaces": False}    # the same, under a menu with its own ›
        files = {p.stem: p for p in (SCREENS.parent / "drafts").glob("*.ansi")}
        self.assertEqual(set(files), set(want))
        for name, typed in want.items():
            with self.subTest(name):
                raw = files[name].read_text()
                self.assertEqual(track.draft(raw), typed)
                if typed:  # the cheap first look must not miss it
                    self.assertTrue(track.maybe_draft(track.RE_SGR.sub("", raw)))

    def test_titles(self):
        self.assertEqual(track.clean_title("✳ Fix the login bug"), "Fix the login bug")
        self.assertEqual(track.clean_title("✳ Claude Code"), "")
        self.assertEqual(track.clean_title("Run echo hi command | proj", "/x/proj"),
                         "Run echo hi command")
        self.assertEqual(track.clean_title("proj", "/x/proj"), "")


if __name__ == "__main__":
    unittest.main()


class LineEditing(unittest.TestCase):
    def test_cursor_moves_without_deleting(self):
        import curses
        from scl import popup
        buf, pos = "fix the bug", 11
        for k in (curses.KEY_LEFT,) * 3:
            buf, pos = popup.edit(buf, pos, k)
        self.assertEqual((buf, pos), ("fix the bug", 8))
        buf, pos = popup.edit(buf, pos, "X")
        self.assertEqual((buf, pos), ("fix the Xbug", 9))
        buf, pos = popup.edit(buf, pos, curses.KEY_BACKSPACE)
        buf, pos = popup.edit(buf, pos, curses.KEY_DC)
        self.assertEqual((buf, pos), ("fix the ug", 8))
        buf, pos = popup.edit(buf, pos, "\x17")          # ctrl-w
        self.assertEqual((buf, pos), ("fix ug", 4))
        buf, pos = popup.edit(buf, pos, curses.KEY_HOME)
        buf, pos = popup.edit(buf, pos, curses.KEY_LEFT)  # stays at the start
        self.assertEqual(pos, 0)
        buf, pos = popup.edit(buf, pos, curses.KEY_END)
        self.assertEqual(pos, 6)
        self.assertEqual(popup.edit("abc def", 3, "\x0b"), ("abc", 3))
        self.assertEqual(popup.edit("abc def", 3, "\x15"), (" def", 0))

    def test_long_text_keeps_the_cursor_in_view(self):
        from scl import popup
        text = "x" * 50
        self.assertIn("▏", popup.shown(text, 50, 20))
        self.assertTrue(popup.shown(text, 0, 20).startswith("▏"))
        self.assertIn("▏", popup.shown(text, 25, 20))
