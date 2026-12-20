"""Remote selection, polling, and popup regressions (standard library only)."""
import argparse
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scl import cli, mux, popup, remote, sidebar, store, track


class IsolatedStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        paths = {name: home / getattr(store, name).relative_to(store.HOME)
                 for name in ("SESSIONS", "ACCOUNTS", "CONFIG", "STATUS", "HOOKS",
                              "TMUX_CONF", "LOG", "PRESETS", "ENV", "FORGOTTEN")}
        self.patches = patch.multiple(store, HOME=home, **paths)
        self.patches.start()
        self.addCleanup(self.patches.stop)
        store.ACCOUNTS.write_text("local\t/tmp/claude\tclaude\nlocal-code\t/tmp/codex\tcodex\n")
        store.PRESETS.write_text("plan\tclaude\t--permission-mode plan\nfast\tcodex\t--model test-codex\n")
        self.s = sidebar.Sidebar.__new__(sidebar.Sidebar)
        self.s.cfg = {"ask_flags": "off", "auto_update": "off"}
        self.s.rerr, self.s.raccts, self.s.ragents = {}, {}, {}
        self.s.rts, self.s.rlimit, self.s.rfg = {}, set(), {}
        self.s.pushed = set()
        self.s.account = "local"
        self.s.rows, self.s.view, self.s.plist = [], [], []
        self.s.win, self.s.pane, self.s.ui = "@1", "%1", "ui-test"
        self.s.project, self.s.sel, self.s.current, self.s.vanchor = None, None, None, None
        self.s.filter, self.s.history = "", False
        self.s.cwd = self.tmp.name
        self.s.scr = Mock()
        self.s.tmux_version = 3.3
        self.s.raccts["box"] = ["remote-claude", "work"]
        self.s.ragents["box"] = {"remote-claude": "claude", "work": "codex"}

    def choose_codex(self, title, items, callback, *args, **kwargs):
        self.assertIn("Agent / account", title)
        self.assertEqual(items, ["remote-claude\tclaude", "work\tcodex"])
        callback(items[1])

    def test_remote_chat_sends_selected_account(self):
        self.s.pick = self.choose_codex
        with patch.object(remote, "run", return_value=(0, "abcdef\n", "")) as run, \
                patch.object(self.s, "sync"):
            self.s.create_remote("box", "/repo", "claude")
        run.assert_called_once_with("box", ["new", "-d", "/repo", "-a", "work"], 30)

    def test_remote_account_cancel_does_not_start_chat(self):
        self.s.pick = Mock()
        with patch.object(remote, "run") as run:
            self.s.create_remote("box", "/repo", "claude")
        self.s.pick.assert_called_once()
        run.assert_not_called()

    def test_remote_single_account_still_requires_selection(self):
        self.s.raccts["box"] = ["work"]
        self.s.pick = Mock()
        callback = Mock()
        self.s.remote_account("box", callback)
        self.assertEqual(self.s.pick.call_args.args[1], ["work\tcodex"])
        callback.assert_not_called()

    def test_legacy_remote_prompts_for_unknown_agent(self):
        self.s.raccts["box"] = ["work"]
        self.s.ragents["box"] = {}
        menus = []
        def pick(title, items, callback, *args, **kwargs):
            menus.append(items)
            callback(items[-1])
        self.s.pick = pick
        done = Mock()
        self.s.remote_account("box", done)
        self.assertEqual(menus[-1], ["claude", "codex"])
        done.assert_called_once_with("work", "codex")

    def test_remote_flags_match_agent_not_local_default(self):
        self.s.cfg["ask_flags"] = "on"
        menus = []
        def pick(title, items, callback, *args, **kwargs):
            menus.append(items)
            if "Agent / account" in title:
                callback(items[1])
            else:
                self.assertTrue(any("--model test-codex" in item for item in items))
                self.assertFalse(any("permission-mode" in item for item in items))
                callback([], 1)
        self.s.pick = pick
        with patch.object(remote, "run", return_value=(0, "abcdef", "")) as run, \
                patch.object(self.s, "sync"):
            self.s.create_remote("box", "/repo", "claude")
        self.assertEqual(len(menus), 2)
        self.assertIn("--flags=--model test-codex", run.call_args.args[1])

    def test_remote_routing_precedes_local_flags(self):
        self.s.cfg["ask_flags"] = "on"
        self.s.view = [{"id": "abcdef", "kind": "remote", "host": "box", "cwd": "/repo"}]
        self.s.sel = "abcdef"
        with patch.object(self.s, "want_flags") as flags, \
                patch.object(self.s, "create_remote") as create:
            self.s.create()
        flags.assert_not_called()
        create.assert_called_once_with("box", "/repo", "claude", None)
        with patch.object(remote, "remotes", return_value={"box": "host"}), \
                patch.object(self.s, "want_flags") as flags, \
                patch.object(self.s, "create_remote") as create:
            self.s.create(cwd="box:/elsewhere")
        flags.assert_not_called()
        create.assert_called_once_with("box", "/elsewhere", "claude", None)

    def test_remote_shell_skips_account_and_flags(self):
        self.s.pick = Mock()
        with patch.object(remote, "run", return_value=(0, "abcdef", "")) as run, \
                patch.object(self.s, "sync"):
            self.s.create_remote("box", "/repo", "shell")
        self.s.pick.assert_not_called()
        self.assertEqual(run.call_args.args[1], ["new", "-d", "/repo", "--shell"])

    def test_new_remote_chat_visible_with_existing_project_filter(self):
        r = store.add(kind="remote", host="box", sid="abcdef", project="box:new", title="chat")
        self.s.project = "old"
        self.s.pick = self.choose_codex
        with patch.object(remote, "run", return_value=(0, "abcdef", "")), \
                patch.object(self.s, "sync"), patch.object(self.s, "open") as opened:
            self.s.create_remote("box", "/repo", "claude")
        self.assertEqual(self.s.project, "box:new")
        self.assertEqual(self.s.sel, r["id"])
        self.assertEqual([v["id"] for v in self.s.view], [r["id"]])
        opened.assert_called_once_with(True)

    def test_remote_terminal_agent_uses_selected_account(self):
        self.s.view = [{"id": "abcdef", "kind": "remote", "host": "box", "account": "terminal"}]
        self.s.sel = "abcdef"
        self.s.plist = [{"id": "abcdef", "pane": "%7"}]
        self.s.pick = self.choose_codex
        with patch.object(mux, "tmux") as tmux, patch.object(mux, "show"), \
                patch.object(self.s, "poll"):
            self.s.start_claude()
        tmux.assert_called_once_with("send-keys", "-t", "%7", "~/.local/bin/scl codex -a work", "Enter")

    def test_unavailable_accounts_does_not_create(self):
        self.s.raccts = {}
        with patch.object(self.s, "sync"), patch.object(remote, "run") as run:
            self.s.create_remote("missing", "/repo", "claude")
        run.assert_not_called()
        self.assertIn("no accounts available", self.s.msg)

    def test_popup_failure_returns_without_sleeping(self):
        def tmux(*args):
            return "test-client\t100\t40" if args[0] == "list-clients" else ""
        with patch.object(mux, "tmux", side_effect=tmux), \
                patch.object(sidebar.time, "sleep", side_effect=AssertionError("must not wait")):
            self.assertIsNone(self.s.popup("input", "Name", 1))
        self.s.scr.clearok.assert_called_once_with(True)

    def test_popup_reads_success_and_cancellation(self):
        for answer, expected in [("ok\nhello", (True, "hello")), ("cancel", (False, ""))]:
            with self.subTest(answer=answer):
                out = store.HOME / f".popup-{os.getpid()}"
                def tmux(*args):
                    if args[0] == "list-clients":
                        return "test-client\t100\t40"
                    out.write_text(answer)
                    return ""
                with patch.object(mux, "tmux", side_effect=tmux):
                    self.assertEqual(self.s.popup("input", "Name", 1), expected)
                self.assertFalse(out.exists())

    def test_empty_menus_are_safe(self):
        with patch.object(self.s, "popup") as show:
            self.s.pick("Empty", [], Mock())
        show.assert_not_called()
        self.assertIsNone(popup.Menu(Mock(), "", "", False).run([], 0))

    def test_unchanged_remote_poll_does_not_reopen_store_per_chat(self):
        r = store.add(kind="remote", host="box", sid="abcdef", project="box:proj",
                      cwd="/repo", account="work", title="chat", tsrc="auto")
        output = "V\t1\tversion\nA\twork\tcodex\nS\tabcdef\tproj\twork\tcodex\tchat\t/repo\tidle\t1\t0\n"
        with patch.object(remote, "run", return_value=(0, output, "")), \
                patch.object(remote, "code_version", return_value="version"), \
                patch.object(store, "_read", wraps=store._read) as reads, \
                patch.object(store, "update", wraps=store.update) as update:
            self.s.sync("box")
        self.assertEqual(reads.call_count, 1)
        update.assert_not_called()
        self.assertEqual(self.s.ragents["box"], {"work": "codex"})
        self.assertEqual(store.get(r["id"])["title"], "chat")

    def test_changed_remote_title_updates_but_user_title_survives(self):
        for source, title in [("auto", "new"), ("user", "custom")]:
            with self.subTest(source=source):
                r = store.add(kind="remote", host="box", sid="abcdef", project="box:proj",
                              cwd="/repo", account="work", title="custom", tsrc=source)
                output = "V\t1\tversion\nA\twork\nS\tabcdef\tproj\twork\tcodex\tnew\t/repo\tidle\t1\t0\n"
                with patch.object(remote, "run", return_value=(0, output, "")), \
                        patch.object(remote, "code_version", return_value="version"):
                    self.s.sync("box")
                self.assertEqual(store.get(r["id"])["title"], title)
                self.assertEqual(self.s.ragents["box"], {"work": "codex"})
                store.remove(r["id"])

    def test_truncated_dump_does_not_close_unlisted_chats(self):
        r = store.add(kind="remote", host="box", sid="ffffff", project="box:proj")
        output = "V\t1\tversion\n" + "A\twork\tcodex\n" * 400
        with patch.object(remote, "run", return_value=(0, output, "")), \
                patch.object(remote, "code_version", return_value="version"), \
                patch.object(mux, "drop_pane") as drop:
            self.s.sync("box")
        drop.assert_not_called()
        self.assertEqual(store.get(r["id"])["state"], "open")

    def test_dump_advertises_account_agents(self):
        output = io.StringIO()
        with patch.object(store, "init"), patch.object(mux, "server_up", return_value=False), \
                patch.object(remote, "code_version", return_value="version"), \
                contextlib.redirect_stdout(output):
            cli.cmd_dump(None)
        self.assertIn("A\tlocal\tclaude\n", output.getvalue())
        self.assertIn("A\tlocal-code\tcodex\n", output.getvalue())

    def test_cli_new_uses_explicit_remote_account(self):
        args = argparse.Namespace(account="local-code", project=None, dir=self.tmp.name,
                                  ssh=None, shell=False, size=None, flags="@fast", title=None)
        with patch.object(mux, "ensure_server"), patch.object(mux, "pool_size"), \
                patch.object(mux, "spawn"), contextlib.redirect_stdout(io.StringIO()):
            cli.cmd_new(args)
        row, = store.load()
        self.assertEqual((row["account"], row["kind"], row["flags"]),
                         ("local-code", "codex", "--model test-codex"))

    def test_added_rows_default_open_and_preserve_explicit_state(self):
        self.assertEqual(store.add(title="default")["state"], "open")
        self.assertEqual(store.add(title="closed", state="closed")["state"], "closed")


class ForegroundCache(unittest.TestCase):
    def setUp(self):
        track._fg.clear()
        self.addCleanup(track._fg.clear)
        self.row = {"kind": "shell"}
        self.pane = {"pane": "%1", "cmd": "node", "tty": "/dev/pts/1"}

    def test_cached_process_is_rechecked_after_expiry(self):
        with patch.object(track, "_agent_from_ps", side_effect=["claude", "codex"]) as ps, \
                patch.object(track.time, "monotonic", side_effect=[0, 1, 6]):
            self.assertEqual(track.agent_in(self.row, self.pane), "claude")
            self.assertEqual(track.agent_in(self.row, self.pane), "claude")
            self.assertEqual(track.agent_in(self.row, self.pane), "codex")
        self.assertEqual(ps.call_count, 2)

    def test_return_to_shell_clears_previous_program(self):
        with patch.object(track, "_agent_from_ps", side_effect=["claude", None]) as ps:
            self.assertEqual(track.agent_in(self.row, self.pane), "claude")
            self.assertIsNone(track.agent_in(self.row, {**self.pane, "cmd": "bash"}))
            self.assertIsNone(track.agent_in(self.row, self.pane))
        self.assertEqual(ps.call_count, 2)

    def test_tty_change_invalidates_cache(self):
        with patch.object(track, "_agent_from_ps", side_effect=[None, "codex"]):
            self.assertIsNone(track.agent_in(self.row, self.pane))
            self.assertEqual(track.agent_in(self.row, {**self.pane, "tty": "/dev/pts/2"}), "codex")


if __name__ == "__main__":
    unittest.main()
