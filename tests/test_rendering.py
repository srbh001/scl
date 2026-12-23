"""Rendering contracts: cell bounds, stable scrolling, and differential output."""
import curses
import time
import unittest
from unittest.mock import Mock, patch
from scl import render, sidebar, theme


class Screen:
    def __init__(self, h=36, w=34):
        self.h, self.w = h, w
        self.grid = [[(' ', 0) for _ in range(w)] for _ in range(h)]
        self.writes, self.refreshes = [], 0
        self.corner_writes = 0

    def getmaxyx(self):
        return self.h, self.w

    def move(self, y, x):
        self.y, self.x = y, x

    def clrtoeol(self):
        self.grid[self.y][self.x:] = [(' ', 0)] * (self.w - self.x)

    def addstr(self, y, x, text, attr):
        if y == self.h - 1 and x + render.width(text) == self.w:
            self.corner_writes += 1
            raise curses.error('cursor would wrap past the bottom-right cell')
        self._write(y, x, text, attr)

    def insstr(self, y, x, text, attr):
        self._write(y, x, text, attr)

    def _write(self, y, x, text, attr):
        assert 0 <= y < self.h and 0 <= x < self.w
        assert x + render.width(text) <= self.w, (x, text, self.w)
        self.writes.append((y, x, text, attr))
        for char, size in render.cells(text):
            if size == 0:
                continue
            self.grid[y][x] = (char, attr)
            for n in range(1, size):
                self.grid[y][x + n] = ('', attr)
            x += size

    def refresh(self):
        self.refreshes += 1
        self.refreshed_cursor = (self.y, self.x)

    def text(self):
        return '\n'.join(''.join(c for c, _ in row) for row in self.grid)


def fixture(h=36, w=34):
    s = sidebar.Sidebar.__new__(sidebar.Sidebar)
    s.scr = Screen(h, w)
    s.frame, s.scroll = render.Frame(s.scr), 0
    s.folded = set()
    s.attachment_job = None
    s.cfg = {'leader': 'C-w'}
    s.project, s.activity, s.history, s.filter = None, False, False, ''
    s.mode, s.msg, s.msg_until, s.vanchor = 'list', '', 0, None
    s.rerr, s.ragents, s.rfg, s.fg, s.seen_at = {}, {}, {}, {}, {}
    s.draft, s.rdraft = set(), set()
    s.account, s.tick = 'personal-long-account', 0
    s.flag_names = {}
    s.view, s.status = [], {}
    for i, (name, project, status, kind) in enumerate([
        ('Fix checkout flow', 'laptop:scl', 'working', 'codex'),
        ('Review API changes', 'laptop:scl', 'waiting', 'claude'),
        ('Import pipeline', 'landvalue:data', 'done', 'agy'),
        ('Build dashboard', 'landvalue:data', 'working', 'codex'),
        ('Debug worker', 'ts-prod:services', 'idle', 'shell'),
    ]):
        row = dict(id=str(i), title=name, project=project, kind=kind, host='',
                   state='open', account='personal', cwd='/home/me/projects/' + project.split(':')[-1],
                   flags='', updated=str(time.time()), created=str(i))
        s.view.append(row)
        s.status[row['id']] = status
    s.rows = s.view
    s.current, s.sel = '0', '1'
    return s


class Rendering(unittest.TestCase):
    def test_folded_machine_keeps_live_attention_counts_and_folders_are_cyan(self):
        s = fixture()
        s.rebuild()
        headings = [x for x in s.list_lines()[0] if isinstance(x, dict)]
        self.assertTrue(all(x['colour'] == 'cyan' for x in headings if x['depth'] == 1))
        s.folded = {('machine', 'local')}
        s.sel = ('machine', 'local')
        with patch.object(theme, 'c', return_value=0):
            s.draw()
            text = s.scr.text()
            self.assertIn('▸ local', text)
            self.assertIn('?1', text)
            self.assertIn('●1', text)
            self.assertIn('◌2', text)
            self.assertNotIn('Review API changes', text)
            s.status['0'] = 'done'
            s.draw()
        self.assertIn('●2', s.scr.text())
        self.assertIn('◌1', s.scr.text())
        self.assertEqual(set(s.hit.values()), {('machine', 'local')})

    def test_bottom_right_does_not_wrap_and_cursor_is_parked_before_refresh(self):
        scr = Screen(4, 12)
        frame = render.Frame(scr)
        frame.begin()
        frame.put(3, 0, 'status line!')
        frame.put(3, 11, '╯')
        frame.flush()
        self.assertEqual(scr.text().splitlines()[-1], 'status line╯')
        self.assertEqual(scr.corner_writes, 0)
        self.assertEqual(scr.refreshed_cursor, (0, 0))

    def test_failed_frame_is_repainted_even_when_content_is_unchanged(self):
        scr = Screen(4, 20)
        frame = render.Frame(scr)
        frame.begin()
        frame.put(0, 0, 'header')
        with patch.object(scr, 'addstr', side_effect=curses.error('resize')):
            frame.flush()
        self.assertIsNone(frame.previous)
        frame.begin()
        frame.put(0, 0, 'header')
        frame.flush()
        self.assertTrue(scr.text().startswith('header'))
        self.assertIsNotNone(frame.previous)

    def test_machine_tree_sorts_hosts_and_folders_and_keeps_colon_names(self):
        s = fixture(50, 50)
        specs = [('remote', 'z-box', 'z-box:alpha'),
                 ('remote', 'a-box', 'a-box:zulu'),
                 ('shell', '', 'local:folder'),
                 ('remote', 'a-box', 'a-box:alpha'),
                 ('remote', 'a-box', 'a-box:alpha')]
        for row, (kind, host, project) in zip(s.rows, specs):
            row.update(kind=kind, host=host, project=project)
        s.rebuild()
        self.assertEqual([r['id'] for r in s.view], ['2', '3', '4', '1', '0'])
        lines, _ = s.list_lines()
        headings = [(line['heading'], line['depth'], line['count']) for line in lines if isinstance(line, dict)]
        self.assertEqual(headings, [('local', 0, 1), ('local:folder', 1, 1),
                                    ('a-box', 0, 3), ('alpha', 1, 2), ('zulu', 1, 1),
                                    ('z-box', 0, 1), ('alpha', 1, 1)])
        with patch.object(theme, 'c', return_value=0):
            s.draw()
        self.assertIn('   ▾ local:folder', s.scr.text())
        self.assertNotIn(' / ', s.scr.text())
        s.project = 'a-box:alpha'
        s.rebuild()
        with patch.object(theme, 'c', return_value=0):
            s.draw()
        self.assertIn('a-box:alpha', s.scr.text())
        self.assertEqual([r['id'] for r in s.view], ['3', '4'])

    def test_clip_respects_wide_and_combining_cells(self):
        self.assertEqual(render.clip('界界界', 5, True), '界界…')
        self.assertEqual(render.width('cafe\u0301'), 4)
        self.assertEqual(render.clip('cafe\u0301', 4), 'cafe\u0301')
        self.assertEqual(render.clip('a\x1bb\nc', 3), 'abc')
        self.assertEqual(render.clip('wide', 0, True), '')

    def test_idle_frame_writes_nothing_and_only_changed_row_repaints(self):
        scr = Screen(4, 20)
        frame = render.Frame(scr)
        for text in ('first', 'first', 'changed'):
            before = len(scr.writes)
            frame.begin()
            frame.put(0, 0, text)
            frame.put(1, 0, 'unchanged')
            frame.flush()
            if text == 'changed':
                self.assertEqual({r[0] for r in scr.writes[before:]}, {0})
        self.assertEqual(scr.refreshes, 2)
        frame.invalidate()
        frame.begin()
        frame.put(0, 0, 'changed')
        frame.put(1, 0, 'unchanged')
        frame.flush()
        self.assertEqual(scr.refreshes, 3)

    def test_shorter_rows_clear_previous_text(self):
        scr = Screen(3, 20)
        frame = render.Frame(scr)
        frame.begin(); frame.put(0, 0, 'long previous title'); frame.flush()
        frame.begin(); frame.put(0, 0, 'new'); frame.flush()
        self.assertEqual(scr.text().splitlines()[0], 'new' + ' ' * 17)

    def test_viewport_stays_still_until_selection_reaches_edge(self):
        self.assertEqual(render.viewport(0, 6, 40, 12), 0)
        self.assertEqual(render.viewport(0, 11, 40, 12), 1)
        self.assertEqual(render.viewport(8, 10, 40, 12), 8)
        self.assertEqual(render.viewport(8, 7, 40, 12), 7)
        self.assertEqual(render.viewport(30, 39, 40, 12), 28)

    def test_narrow_and_wide_layouts_keep_status_context_and_selection(self):
        with patch.object(theme, 'c', return_value=0):
            for h, w in ((36, 34), (24, 26), (50, 60)):
                s = fixture(h, w)
                s.view[0]['title'] = '修复界面 e\u0301' * 15
                s.draw()
                text = s.scr.text()
                self.assertIn('BROWSE', text)
                self.assertIn('needs you', text)
                self.assertIn('2/5', text.splitlines()[-1])
                self.assertIn('1', s.hit.values())
                self.assertIn('/projects/scl', text)
                s.scr.writes.clear()
                s.draw()
                self.assertEqual(s.scr.writes, [])

    def test_draft_marker_shows_for_other_chats_only(self):
        with patch.object(theme, 'c', return_value=0):
            for w in (34, 60):
                s = fixture(36, w)
                s.current = '1'
                s.draft, s.rdraft = {'1', '2'}, {'4'}
                s.draw()
                lines = s.scr.text().splitlines()
                marked = {s.hit[y] for y, line in enumerate(lines) if '✎ draft' in line}
                self.assertEqual(marked, {'2', '4'})  # not the chat on screen

    def test_spinner_updates_only_working_title_rows(self):
        s = fixture()
        with patch.object(theme, 'c', return_value=0):
            s.draw()
            s.scr.writes.clear()
            s.tick += 1
            s.draw()
        changed = {r[0] for r in s.scr.writes}
        self.assertTrue(changed)
        self.assertEqual({s.hit[y] for y in changed}, {'0', '3'})

    def test_resize_invalidates_and_small_panel_has_no_stale_mouse_targets(self):
        s = fixture()
        with patch.object(theme, 'c', return_value=0):
            s.draw()
            s.scr = Screen(10, 20)
            s.frame.screen = s.scr
            s.draw()
        self.assertIn('Enlarge the panel', s.scr.text())
        self.assertEqual(s.hit, {})


if __name__ == '__main__':
    unittest.main()
