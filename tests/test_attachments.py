"""Attachment routing, private storage, clipboard readers, and draft-only insertion."""
import base64
import contextlib
import io
import json
import queue
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scl import attachments as a, cli, mux, sidebar, store

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')
ROW = dict(id='123abc', kind='codex', state='open', host='', sid='', title='Test')
PANE = dict(pane='%5', dead=False, id=ROW['id'], win='@1')


class Attachments(unittest.TestCase):
    def test_rejects_text_truncated_oversize_and_huge_dimensions(self):
        self.assertEqual(a.validate(PNG), PNG)
        for data in (b'text', PNG[:-1], PNG[:16] + b'\xff' * 8 + PNG[24:]):
            with self.subTest(data=data), self.assertRaises(a.AttachmentError):
                a.validate(data)
        with patch.object(a, 'MAX_BYTES', 10), self.assertRaises(a.AttachmentError):
            a.validate(PNG)

    def test_mac_png_and_tiff_clipboard(self):
        for kind in ('png', 'tiff'):
            with self.subTest(kind=kind):
                def run(args, **kw):
                    Path(args[-1]).write_bytes(PNG if kind == 'png' or args[0].endswith('sips') else b'TIFF')
                    return subprocess.CompletedProcess(args, 0, (kind + '\n').encode(), b'')
                with patch.object(a.sys, 'platform', 'darwin'), patch.object(a.subprocess, 'run', side_effect=run) as command:
                    self.assertEqual(a.clipboard_image(), PNG)
                self.assertEqual(command.call_count, 1 if kind == 'png' else 2)
                self.assertNotIn('clearContents', a.MAC_CLIPBOARD)

    def test_empty_mac_clipboard_does_not_convert(self):
        with patch.object(a.sys, 'platform', 'darwin'), patch.object(a.subprocess, 'run', return_value=
                subprocess.CompletedProcess([], 1, b'', b'Copy an image first')) as command:
            with self.assertRaisesRegex(a.AttachmentError, 'Copy an image'):
                a.clipboard_image()
            self.assertEqual(command.call_count, 1)

    def test_target_rejects_closed_missing_dead_nonagent_and_invalid_id(self):
        with patch.object(store, 'get') as get, patch.object(mux, 'pane_of') as pane:
            for row, terminal in ((None, PANE), ({**ROW, 'state': 'closed'}, PANE),
                                  (ROW, None), (ROW, {**PANE, 'dead': True}),
                                  ({**ROW, 'kind': 'ssh'}, PANE)):
                get.return_value, pane.return_value = row, terminal
                with self.assertRaises(a.AttachmentError):
                    a.target(ROW['id'])
            get.reset_mock()
            with self.assertRaises(a.AttachmentError):
                a.target('../../escape')
            get.assert_not_called()

    def test_receive_private_unique_files_and_bracketed_draft_paste(self):
        with tempfile.TemporaryDirectory(prefix="scl images '") as tmp, patch.object(store, 'HOME', Path(tmp)), \
                patch.object(a, 'target', return_value=PANE), patch.object(mux, 'tmux', return_value='') as tmux:
            paths = [Path(a.receive(ROW['id'], PNG)) for _ in range(2)]
            self.assertNotEqual(*paths)
            for path in paths:
                self.assertEqual(path.read_bytes(), PNG)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            calls = tmux.call_args_list
            self.assertEqual([c.args[0] for c in calls], ['set-buffer', 'paste-buffer'] * 2)
            self.assertIn('-p', calls[1].args)
            self.assertIn('-d', calls[1].args)
            self.assertEqual(calls[1].args[-1], '%5')
            self.assertNotIn('\n', calls[0].args[-1])
            self.assertNotIn('\r', calls[0].args[-1])

    def test_restarted_chat_is_not_pasted_into(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, 'HOME', Path(tmp)), \
                patch.object(a, 'target', side_effect=[PANE, {**PANE, 'pane': '%6'}]), \
                patch.object(a, 'paste_path') as paste:
            with self.assertRaisesRegex(a.AttachmentError, 'restarted'):
                a.receive(ROW['id'], PNG)
            paste.assert_not_called()

    def test_failed_paste_cleans_its_buffer(self):
        with patch.object(mux, 'tmux', side_effect=['', RuntimeError('gone'), '']) as tmux:
            with self.assertRaises(RuntimeError):
                a.paste_path('%5', '/tmp/image.png')
            self.assertEqual(tmux.call_args.args[0], 'delete-buffer')
            self.assertEqual(tmux.call_args.args[-1], tmux.call_args_list[0].args[2])

    def test_remote_routes_bytes_and_owner_id_without_local_paste(self):
        row = {**ROW, 'kind': 'remote', 'host': 'box', 'sid': 'abcdef'}
        with patch.object(a.remote, 'remotes', return_value={'box': 'sshbox'}), \
                patch.object(a.remote, 'sh', return_value=(0, json.dumps(dict(id='abcdef', path='/home/other/image.png')), '')) as ssh, \
                patch.object(a, 'paste_path') as paste, patch.object(a, 'clipboard_image', return_value=PNG):
            self.assertEqual(a.attach(row), '/home/other/image.png')
            self.assertEqual(ssh.call_args.args, ('box', a.remote.RSCL + ' _receive-image abcdef', 60, PNG))
            paste.assert_not_called()
            for reply, error in (((1, '', 'invalid choice: _receive-image'), 'Update SCL'),
                                 ((1, '', 'host verification failed'), 'host verification failed'),
                                 ((0, '{}', ''), 'check the chat before retrying')):
                ssh.return_value = reply
                with self.assertRaisesRegex(a.AttachmentError, error):
                    a.attach(row, PNG)

    def test_receiver_checks_target_before_reading_and_returns_json(self):
        stream = SimpleNamespace(buffer=Mock())
        stream.buffer.read.return_value = PNG
        with patch.object(cli.sys, 'stdin', stream), patch.object(a, 'target'), \
                patch.object(a, 'receive', return_value='/home/owner/image.png') as receive, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(['_receive-image', '123abc']), 0)
            self.assertEqual(json.loads(output.getvalue()), dict(id='123abc', path='/home/owner/image.png'))
            receive.assert_called_once_with('123abc', PNG)
            stream.buffer.read.assert_called_once_with(a.MAX_BYTES + 1)
        stream.buffer.reset_mock()
        with patch.object(cli.sys, 'stdin', stream), patch.object(a, 'target', side_effect=a.AttachmentError('closed')), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(['_receive-image', '123abc']), 1)
            stream.buffer.read.assert_not_called()

    def test_saved_file_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'image.png'
            path.write_bytes(PNG)
            with patch.object(store, 'get', return_value=ROW), patch.object(a, 'attach', return_value='/image.png') as attach, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main(['attach-image', ROW['id'], '--file', str(path)]), 0)
                attach.assert_called_once_with(ROW, PNG)
                self.assertEqual(output.getvalue(), '/image.png\n')

    def panel(self):
        s = sidebar.Sidebar.__new__(sidebar.Sidebar)
        s.attachment_job, s.attachment_results = None, queue.SimpleQueue()
        s.sel, s.current, s.mode, s.win, s.pane = ROW['id'], ROW['id'], 'list', '@1', '%0'
        s.row, s.jump, s.say = Mock(return_value=ROW), Mock(), Mock()
        return s

    def test_background_upload_pins_destination_and_does_not_steal_navigation(self):
        s = self.panel()
        started, release = threading.Event(), threading.Event()
        def attach(row):
            started.set()
            self.assertTrue(release.wait(3))
            self.assertEqual(row['id'], ROW['id'])
        with patch.object(a, 'attach', side_effect=attach) as upload:
            s.attach_image()
            self.assertTrue(started.wait(3))
            s.attach_image()  # no duplicate while busy
            self.assertEqual(upload.call_count, 1)
            s.sel, s.current = 'other', 'other'
            release.set()
            result = s.attachment_results.get(timeout=3)
            s.attachment_results.put(result)
            s.poll_attachment()
        s.jump.assert_not_called()
        self.assertIsNone(s.attachment_job)
        s.say.assert_called_with('image attached — message not sent', 6)

    def test_leader_uses_displayed_chat_without_changing_focus(self):
        s = self.panel()
        s.sel = 'different-highlight'
        with patch.object(mux, 'panes', return_value=[PANE]), patch.object(store, 'get', return_value=ROW), \
                patch.object(a, 'attach') as attach:
            s.key('\x19')
            result = s.attachment_results.get(timeout=3)
            s.attachment_results.put(result)
            s.poll_attachment()
            attach.assert_called_once_with(ROW)
        s.jump.assert_not_called()

    def test_sidebar_success_focuses_target_only_if_still_in_sidebar(self):
        for active in (True, False):
            with self.subTest(active=active):
                s = self.panel()
                with patch.object(a, 'attach'), patch.object(mux, 'panes', return_value=[dict(pane='%0', active=active)]):
                    s.attach_image()
                    result = s.attachment_results.get(timeout=3)
                    s.attachment_results.put(result)
                    s.poll_attachment()
                self.assertEqual(s.jump.call_count, int(active))

    def test_heading_does_not_read_clipboard(self):
        s = self.panel()
        s.row.return_value = None
        with patch.object(a, 'attach') as attach:
            s.attach_image()
        attach.assert_not_called()
        self.assertIsNone(s.attachment_job)


if __name__ == '__main__':
    unittest.main()
