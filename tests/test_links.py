"""Clicked file resolution, download ownership, and desktop opening contracts."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scl import cli, links, mux, store

ROW = dict(id='123abc', kind='codex', cwd='/project', host='', sid='')


class Links(unittest.TestCase):
    def test_click_urls_paths_citations_and_punctuation(self):
        for source, expected in (
            ('https://example.com/a?q=x&b=2.', 'https://example.com/a?q=x&b=2'),
            ('https://example.com/docs_(one)).', 'https://example.com/docs_(one)'),
            ('www.example.com', 'https://www.example.com'),
            ('src/notes.md:12:3', 'src/notes.md'),
            ('README.md#L20-L25', 'README.md'),
            ('README.md#setup', 'README.md#setup'),
            ('/tmp/image.png', '/tmp/image.png'),
            ('README', 'README'),
        ):
            with self.subTest(source=source):
                self.assertEqual(links.clicked_reference(source), expected)
        for value in ('hello', '', 'javascript:alert(1)'):
            with self.subTest(value=value), self.assertRaises(links.LinkError):
                links.clicked_reference(value)

    def test_markdown_labels_spaces_nested_parens_and_unicode_cells(self):
        line = '📎 [read notes](<folder/my notes (draft).md>) and next'
        for column in (4, 15, 28):
            self.assertEqual(links.clicked_reference('notes', line, column), 'folder/my notes (draft).md')
        self.assertEqual(links.clicked_reference('x', '[docs](notes.md "title")', 2), 'notes.md')
        self.assertEqual(links.clicked_reference('x', '`folder/my notes.md`', 8), 'folder/my notes.md')
        line = 'one.md two.md'
        self.assertEqual(links.clicked_reference('one.md', line, 9), 'two.md')

    def test_osc_hyperlink_wins_over_visible_label_and_rejects_schemes(self):
        self.assertEqual(links.clicked_reference('click', hyperlink='https://example.org/real'), 'https://example.org/real')
        for value in ('javascript:alert(1)', 'data:text/html,hello', 'https://', 'https://a/\ncommand'):
            with self.subTest(value=value), self.assertRaises(links.LinkError):
                links.clicked_reference('click', hyperlink=value)

    def test_file_url_decoding_and_owner_cwd(self):
        with patch.object(store, 'get', return_value=ROW), patch.object(mux, 'pane_of', return_value={'path': '/actual/project'}):
            self.assertEqual(links.owner_file('123abc', 'file:///tmp/my%20notes.md#L20'), Path('/tmp/my notes.md'))
            self.assertEqual(links.owner_file('123abc', 'notes.md:20'), Path('/actual/project/notes.md'))
            self.assertEqual(links.owner_file('123abc', 'notes.md#setup'), Path('/actual/project/notes.md'))
        with patch.object(store, 'get', return_value={**ROW, 'kind': 'remote'}), self.assertRaises(links.LinkError):
            links.owner_file('123abc', '/tmp/notes.md')
        with self.assertRaises(links.LinkError):
            links.owner_file('../../escape', 'notes.md')

    def test_download_never_overwrites_and_cleans_failed_partial(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SCL_DOWNLOAD_DIR=tmp):
            existing = Path(tmp) / 'report.pdf'
            existing.write_bytes(b'original')
            def fetch(out):
                out.write(b'new')
                return '../../report.pdf'
            path = links.save_download(fetch)
            self.assertEqual(path.name, 'report (1).pdf')
            self.assertEqual(existing.read_bytes(), b'original')
            self.assertEqual(path.read_bytes(), b'new')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            def fail(out):
                out.write(b'partial')
                raise links.LinkError('failed')
            with self.assertRaises(links.LinkError):
                links.save_download(fail)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ['report (1).pdf', 'report.pdf'])

    def test_local_markdown_opens_original_but_pdf_and_image_are_copied(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SCL_DOWNLOAD_DIR=tmp + '/downloads'), \
                patch.object(links, 'open_default') as opener:
            for name in ('notes.md', 'report.pdf', 'image.png'):
                path = Path(tmp) / name
                path.write_bytes(b'content')
                with patch.object(links, 'owner_file', return_value=path):
                    result = links.open_reference(ROW, name)
                if name.endswith('.md'):
                    opener.assert_called_once_with(path)
                    self.assertEqual(result, 'Opened notes.md')
                else:
                    self.assertEqual((Path(tmp) / 'downloads' / name).read_bytes(), b'content')
                    self.assertIn('Saved to', result)
            self.assertEqual(opener.call_count, 1)

    def test_remote_routes_to_owner_before_opening_local_copy(self):
        row = {**ROW, 'kind': 'remote', 'host': 'box', 'sid': 'abcdef'}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SCL_DOWNLOAD_DIR=tmp), \
                patch.object(links, 'open_default') as opener:
            def fetch(owner, value, out):
                self.assertEqual(owner, row)
                self.assertEqual(value, 'notes.md')
                out.write(b'remote notes')
                return 'notes.md'
            with patch.object(links, 'fetch_remote', side_effect=fetch), patch.object(links, 'owner_file') as local:
                links.open_reference(row, 'notes.md')
                local.assert_not_called()
            opener.assert_called_once_with(Path(tmp) / 'notes.md')
            self.assertEqual((Path(tmp) / 'notes.md').read_bytes(), b'remote notes')

    def test_remote_stream_protocol_handles_incomplete_and_invalid_replies(self):
        row = {**ROW, 'kind': 'remote', 'host': 'box', 'sid': 'abcdef'}
        payloads = (
            (b'{"name":"notes.md","size":3}\nabc', True),
            (b'{"name":"notes.md","size":3}\nab', False),
            (b'{"name":"notes.md","size":2}\nabc', False),
            (b'{"name":"notes.md","size":99999999999}\n', False),
            (b'not JSON\n', False),
        )
        for payload, success in payloads:
            with self.subTest(payload=payload):
                proc = Mock(stdout=io.BytesIO(payload))
                proc.wait.return_value = 0
                proc.poll.return_value = 0
                with patch.object(links.remote, 'remotes', return_value={'box': 'ssh-box'}), \
                        patch.object(links.subprocess, 'Popen', return_value=proc) as start, \
                        patch.object(links.threading, 'Timer') as timer:
                    output = io.BytesIO()
                    if success:
                        self.assertEqual(links.fetch_remote(row, 'notes with spaces.md', output), 'notes.md')
                        self.assertEqual(output.getvalue(), b'abc')
                    else:
                        with self.assertRaises(links.LinkError):
                            links.fetch_remote(row, 'notes with spaces.md', output)
                    self.assertIn("_read-file abcdef -- 'notes with spaces.md'", start.call_args.args[0][-1])
                    timer.return_value.cancel.assert_called_once()

    def test_regular_file_endpoint_is_binary_and_refuses_fifo_and_oversize(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'image.png'
            path.write_bytes(b'\x00\xff\x80\nPNG')
            out = io.BytesIO()
            with patch.object(links, 'owner_file', return_value=path):
                links.send_file('123abc', 'image.png', out)
            header, content = out.getvalue().split(b'\n', 1)
            self.assertEqual(json.loads(header), {'name': 'image.png', 'size': 7})
            self.assertEqual(content, path.read_bytes())
            fifo = Path(tmp) / 'pipe'
            os.mkfifo(fifo)
            with self.assertRaises(links.LinkError):
                links.open_regular(fifo)
            with patch.object(links, 'MAX_BYTES', 2), self.assertRaises(links.LinkError):
                links.open_regular(path)
            with self.assertRaises(links.LinkError):
                links.copy_stream(io.BytesIO(b'1234'), io.BytesIO(), 3)

    def response(self, data, name='', kind='application/octet-stream', url='https://example.org/download'):
        response = io.BytesIO(data)
        response.headers = Message()
        response.headers['Content-Type'] = kind
        if name:
            response.headers['Content-Disposition'] = 'attachment; filename="' + name + '"'
        response.geturl = lambda: url
        return response

    def test_extensionless_http_pdf_downloads_and_web_page_opens_browser(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SCL_DOWNLOAD_DIR=tmp), \
                patch.object(links, 'open_default') as opener:
            with patch.object(links, 'web_request', side_effect=[self.response(b'', kind='application/pdf'),
                      self.response(b'%PDF', name='result.pdf', kind='application/pdf')]) as request:
                links.open_reference(None, 'https://example.org/download')
                opener.assert_not_called()
                self.assertEqual((Path(tmp) / 'result.pdf').read_bytes(), b'%PDF')
                self.assertEqual(request.call_args_list[0].args[-1], 'HEAD')
            with patch.object(links, 'web_request', return_value=self.response(b'', kind='text/html')):
                links.open_reference(None, 'https://example.org/page')
                opener.assert_called_once_with('https://example.org/page')

    def test_mac_opener_uses_literal_argv_not_a_shell(self):
        with patch.object(links.sys, 'platform', 'darwin'), patch.object(links.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as run:
            value = '/tmp/notes $(echo oops).md'
            links.open_default(value)
            self.assertEqual(run.call_args.args[0], ['/usr/bin/open', value])
            self.assertNotIn('shell', run.call_args.kwargs)

    def test_download_filename_is_flat_short_and_nonempty(self):
        for name in ('../../report.pdf', '..\\report.pdf', '\n', '.', '🦊' * 200 + '.pdf'):
            result = links.safe_name(name)
            self.assertTrue(result)
            self.assertNotIn('/', result)
            self.assertNotIn('\\', result)
            self.assertLessEqual(len(result.encode()), 200)

    def test_click_uses_clicked_pane_and_does_not_change_focus(self):
        args = SimpleNamespace(word='notes.md', line='', x=1, left=0, hyperlink='', pane='%9', client='client')
        with patch.object(mux, 'panes', return_value=[dict(pane='%9', id='123abc')]), \
                patch.object(store, 'get', return_value=ROW), patch.object(links, 'notify') as notify, \
                patch.object(links, 'open_reference', return_value='Opened notes.md') as open_ref:
            self.assertEqual(links.open_click(args), 0)
            open_ref.assert_called_once_with(ROW, 'notes.md')
            notify.assert_called_with('client', 'Opened notes.md')
            open_ref.side_effect = links.LinkError('gone')
            self.assertEqual(links.open_click(args), 0)
            notify.assert_called_with('client', 'gone')

    def test_status_message_does_not_expand_tmux_formats(self):
        with patch.object(mux, 'tmux') as tmux:
            links.notify('client', 'Saved #(touch bad)\nfile')
            self.assertEqual(tmux.call_args.args[-1], 'Saved ##(touch bad) file')

    def test_read_file_cli_protocol(self):
        stdout = SimpleNamespace(buffer=io.BytesIO())
        with patch.object(cli.sys, 'stdout', stdout), patch.object(links, 'send_file') as send:
            self.assertEqual(cli.main(['_read-file', '123abc', '--', 'file with spaces.md']), 0)
            send.assert_called_once_with('123abc', 'file with spaces.md', stdout.buffer)


if __name__ == '__main__':
    unittest.main()
