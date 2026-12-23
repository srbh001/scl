"""Remote selection, polling, and popup regressions (standard library only)."""
import argparse
import contextlib
import curses
import io
import json
import os
import shlex
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scl import agy, cli, mux, navigation, popup, remote, render, sidebar, store, track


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
        self.s.attachment_job = None
        self.s.cfg = {"ask_flags": "off", "auto_update": "off", "leader": "C-w"}
        self.s.rerr, self.s.raccts, self.s.ragents = {}, {}, {}
        self.s.rts, self.s.rlimit, self.s.rfg = {}, set(), {}
        self.s.draft, self.s.rdraft = set(), set()
        self.s.sync_wake = threading.Event()
        self.s.status, self.s.seen_at, self.s.miss, self.s.fg = {}, {}, {}, {}
        self.s.pushed = set()
        self.s.account = "local"
        self.s.rows, self.s.view, self.s.plist = [], [], []
        self.s.win, self.s.pane, self.s.ui = "@1", "%1", "ui-test"
        self.s.project, self.s.sel, self.s.current, self.s.vanchor = None, None, None, None
        self.s.filter, self.s.history = "", False
        self.s.activity = False
        self.s.folded = set()
        self.s.navigation = navigation.History()
        self.s.cwd = self.tmp.name
        self.s.scr = Mock()
        self.s.frame = render.Frame(self.s.scr)
        self.s.scroll = 0
        self.s.tmux_version = 3.3
        self.s.raccts["box"] = ["remote-claude", "work"]
        self.s.ragents["box"] = {"remote-claude": "claude", "work": "codex"}

    def test_search_cancel_preserves_filters_and_unread_completion(self):
        row = store.add(kind="remote", host="box", account="work", project="box:other", title="Fix search")
        store.set_status(row["id"], "done", "remote", ts=100)
        self.s.rows, self.s.status = store.load(), {row["id"]: "done"}
        self.s.project, self.s.filter = "local", "unrelated"
        with patch.object(self.s, "poll"), patch.object(self.s, "popup", return_value=(False, "")) as show, \
                patch.object(self.s, "jump") as jump:
            self.s.switcher()
        items = json.loads(show.call_args.kwargs["items"])
        self.assertEqual(navigation.search(items, "BOX codex")[0]["id"], row["id"])
        jump.assert_not_called()
        self.assertEqual((self.s.project, self.s.filter), ("local", "unrelated"))
        self.assertEqual(store.get_status(row["id"])["status"], "done")
        self.assertIsNone(store.pending_seen(row["id"]))

    def test_search_accept_opens_across_projects_and_acknowledges_only_target(self):
        rows = [store.add(kind="remote", host="box", project="box:other", title=title)
                for title in ("first", "target")]
        for row in rows:
            store.set_status(row["id"], "done", "remote", ts=100)
        self.s.rows = store.load()
        self.s.status = {r["id"]: "done" for r in rows}
        self.s.project, self.s.filter = "local", "unrelated"
        with patch.object(self.s, "poll"), patch.object(self.s, "popup", return_value=(True, rows[1]["id"])), \
                patch.object(mux, "show") as show, patch.object(mux, "pane_of", return_value="%5"):
            self.s.switcher()
        self.assertEqual(self.s.current, rows[1]["id"])
        self.assertEqual((self.s.project, self.s.filter), (None, ""))
        show.assert_called_once()
        self.assertEqual(store.get_status(rows[0]["id"])["status"], "done")
        self.assertEqual(store.get_status(rows[1]["id"])["status"], "idle")
        self.assertEqual(store.pending_seen(rows[1]["id"]), 100)

    def test_switcher_recent_first_and_excludes_closed_hidden_chats(self):
        a = store.add(title="Alpha", kind="shell")
        b = store.add(title="Zulu", kind="shell")
        store.add(title="Closed", state="closed")
        store.add(title="Hidden", state="hidden")
        self.s.rows = store.load()
        self.s.navigation.visit(b["id"])
        with patch.object(self.s, "poll"), patch.object(self.s, "search") as search:
            self.s.switcher()
        self.assertEqual([r["id"] for r in search.call_args.args[1]], [b["id"], a["id"]])

    def test_attention_orders_questions_before_done_and_skips_offline(self):
        done = store.add(title="done", project="a")
        waiting = store.add(title="question", project="z")
        offline = store.add(kind="remote", host="offline", title="stale")
        closed = store.add(state="closed", title="closed")
        self.s.rows = store.load()
        self.s.status = {done["id"]: "done", waiting["id"]: "waiting",
                         offline["id"]: "waiting", closed["id"]: "done"}
        self.s.rerr["offline"] = "unreachable"
        with patch.object(self.s, "poll"), patch.object(self.s, "jump") as jump:
            self.s.next_attention()
            jump.assert_called_with(waiting["id"])
            self.s.current = waiting["id"]
            self.s.next_attention()
            jump.assert_called_with(done["id"])

    def test_activity_groups_sort_status_before_project(self):
        rows = [store.add(title=title, project=project) for title, project in
                (("idle", "a"), ("working", "b"), ("done", "c"), ("waiting", "z"))]
        self.s.rows = store.load()
        self.s.status = {r["id"]: r["title"] for r in rows}
        self.s.toggle_activity()
        self.assertEqual([r["title"] for r in self.s.view], ["waiting", "done", "working", "idle"])
        self.s.toggle_activity()
        self.assertEqual([r["title"] for r in self.s.view], ["idle", "working", "done", "waiting"])

    def test_new_panel_defaults_to_machine_tree_even_with_old_activity_preference(self):
        store.set_state("activity_view", "1")
        with patch.object(mux, "tmux", return_value=""), patch.object(sidebar.Sidebar, "poll"), \
                patch.object(sidebar.threading, "Thread"):
            panel = sidebar.Sidebar(Mock(), None, None, None)
        self.assertFalse(panel.activity)

    def test_folding_preserves_notifications_and_remembers_nested_choices(self):
        row = store.add(kind="remote", host="box", project="box:repo", title="ready")
        store.set_status(row["id"], "done", "remote", ts=100)
        self.s.rows = store.load()
        self.s.status[row["id"]] = "done"
        self.s.rebuild()
        folder, machine = ("folder", "box", "repo"), ("machine", "box")
        self.s.fold(folder)
        self.assertEqual(self.s.visible_rows(), [])
        self.assertEqual(self.s.sel, folder)
        self.s.fold(machine)
        self.assertEqual(self.s.tree_items(), [machine])
        self.assertEqual(sidebar.Sidebar.load_folds(), {machine, folder})
        self.assertEqual(store.get_status(row["id"])["status"], "done")
        self.assertIsNone(store.pending_seen(row["id"]))
        self.s.fold(machine)
        self.assertIn(folder, self.s.folded)
        self.assertEqual(self.s.visible_rows(), [])

    def test_jump_reveals_only_target_parents_and_acknowledges_target(self):
        row = store.add(kind="remote", host="box", project="box:repo", title="ready")
        store.set_status(row["id"], "done", "remote", ts=100)
        self.s.folded = {("machine", "box"), ("folder", "box", "repo"), ("folder", "box", "other")}
        with patch.object(mux, "show"), patch.object(mux, "pane_of", return_value="%5"):
            self.s.jump(row["id"])
        self.assertEqual(self.s.folded, {("folder", "box", "other")})
        self.assertEqual([r["id"] for r in self.s.visible_rows()], [row["id"]])
        self.assertEqual(store.pending_seen(row["id"]), 100)

    def test_heading_keys_toggle_without_opening_or_deleting_chats(self):
        store.add(kind="shell", project="repo", title="one")
        self.s.rows = store.load()
        self.s.rebuild()
        with patch.object(self.s, "open") as opened, patch.object(self.s, "delete") as deleted:
            self.s.key_list("h")
            self.assertEqual(self.s.sel, ("folder", "local", "repo"))
            self.s.key_list("\n")
            self.assertIn(self.s.sel, self.s.folded)
            self.s.key_list("d")
            self.s.key_list("l")
            self.assertNotIn(self.s.sel, self.s.folded)
            opened.assert_not_called()
            deleted.assert_not_called()

    def test_folded_chats_are_excluded_from_number_keys_and_visual_selection(self):
        rows = [store.add(kind="shell", project=project, title=project) for project in ("a", "b", "c")]
        self.s.rows = store.load()
        self.s.folded = {("folder", "local", "b")}
        self.s.rebuild()
        with patch.object(self.s, "open"):
            self.s.key_list("2")
        self.assertEqual(self.s.sel, rows[2]["id"])
        self.s.vanchor = rows[0]["id"]
        self.assertEqual([r["id"] for r in self.s.chosen()], [rows[0]["id"], rows[2]["id"]])

    def test_new_chat_from_folded_remote_folder_uses_its_machine(self):
        store.add(kind="remote", host="box", project="box:repo", cwd="/work/repo")
        self.s.rows = store.load()
        self.s.rebuild()
        self.s.fold(("folder", "box", "repo"))
        with patch.object(self.s, "create_remote") as create:
            self.s.key_list("n")
        create.assert_called_once_with("box", "/work/repo", "claude", None)

    def test_back_forward_open_chats_without_destroying_forward_history(self):
        rows = [store.add(kind="shell", title=str(i)) for i in range(3)]
        self.s.plist = [{"pane": "%5", "id": rows[0]["id"]}]
        with patch.object(mux, "show") as show:
            for row in rows:
                self.s.jump(row["id"])
            self.assertIsNone(show.call_args.args[-1], "rapid switches reused the pre-swap pane layout")
            self.s.navigate(-1)
            self.assertEqual(self.s.current, rows[1]["id"])
            self.s.navigate(1)
            self.assertEqual(self.s.current, rows[2]["id"])
            store.update(rows[1]["id"], state="closed")
            self.s.navigate(-1)
            self.assertEqual(self.s.current, rows[0]["id"])

    def test_palette_new_still_asks_for_harness_before_launch(self):
        with patch.object(self.s, "popup", return_value=(True, "new")), \
                patch.object(self.s, "pick") as pick, patch.object(mux, "spawn") as spawn:
            self.s.command_palette()
        self.assertIn("Agent / account", pick.call_args.args[0])
        spawn.assert_not_called()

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
        self.assertEqual(menus[-1], ["claude", "codex", "agy"])
        done.assert_called_once_with("work", "agy")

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


    def remote_done(self, ts=100.123456):
        row = store.add(kind="remote", host="box", sid="abcdef", project="box:proj",
                        cwd="/repo", account="work", title="chat", tsrc="auto")
        store.set_status(row["id"], "done", "remote", ts=ts)
        return row

    def test_local_new_always_asks_before_flags_or_launch(self):
        for flags in (None, "--model test"):
            with self.subTest(flags=flags):
                self.s.pick = Mock()
                with patch.object(self.s, "want_flags") as flags_menu, patch.object(mux, "new_chat") as new:
                    self.s.create(flags=flags)
                self.assertIn("Agent / account", self.s.pick.call_args.args[0])
                flags_menu.assert_not_called()
                new.assert_not_called()  # canceling the picker cannot create anything

    def test_local_new_asks_even_with_only_one_account(self):
        store.ACCOUNTS.write_text("only\t/tmp/claude\tclaude\n")
        self.s.pick = Mock()
        with patch.object(mux, "new_chat") as new:
            self.s.create()
        self.assertEqual(self.s.pick.call_args.args[1], ["only\tclaude"])
        new.assert_not_called()

    def test_local_new_uses_chosen_harness_and_its_flags(self):
        store.add_account("gravity", store.AGENT_DIR["agy"], "agy")
        self.s.cfg["ask_flags"] = "on"
        def choose(title, items, callback, *args, **kwargs):
            self.assertIn("Agent / account", title)
            self.assertIn("gravity\tagy", items)
            callback("gravity\tagy")
        self.s.pick = choose
        chosen = []
        def flags(kind, value, again, account=None, agent=None):
            chosen.append(account)
            if value is None:
                again("--model test-gravity")
                return True
            return False
        with patch.object(self.s, "want_flags", side_effect=flags), \
                patch.object(mux, "spawn"), patch.object(mux, "show"), patch.object(self.s, "poll"):
            self.s.create()
        row, = store.load()
        self.assertEqual((row["kind"], row["account"], row["flags"]),
                         ("agy", "gravity", "--model test-gravity"))
        self.assertEqual(chosen, ["gravity", "gravity"])

    def test_local_terminal_does_not_ask_for_agent(self):
        self.s.pick = Mock()
        with patch.object(mux, "spawn"), patch.object(mux, "show"), patch.object(self.s, "poll"):
            self.s.create("shell")
        self.s.pick.assert_not_called()
        row, = store.load()
        self.assertEqual(row["kind"], "shell")

    def test_remote_agy_choice_sends_its_account_and_agent_presets(self):
        self.s.raccts["box"] = ["gravity"]
        self.s.ragents["box"] = {"gravity": "agy"}
        self.s.pick = lambda title, items, callback, *a, **kw: callback(items[0])
        with patch.object(self.s, "want_flags", return_value=False) as flags, \
                patch.object(remote, "run", return_value=(0, "abcdef", "")) as run, \
                patch.object(self.s, "sync"):
            self.s.create_remote("box", "/repo", "claude")
        self.assertEqual(flags.call_args.kwargs["agent"], "agy")
        run.assert_called_once_with("box", ["new", "-d", "/repo", "-a", "gravity"], 30)

    def agy_row(self):
        store.add_account("gravity", store.AGENT_DIR["agy"], "agy")
        return store.add(kind="agy", account="gravity", cwd="/repo", title="new chat", tsrc="auto")

    def agy_report(self, row, state, **fields):
        payload = {"conversation_id": "conversation-123", "agent_state": state,
                   "conversation_title": "Fix the test", **fields}
        with patch.dict(os.environ, {"SCL_ID": row["id"]}), \
                patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                contextlib.redirect_stdout(io.StringIO()):
            agy.main()

    def test_agy_command_uses_session_settings_and_exact_resume_id(self):
        row = self.agy_row()
        row = store.update(row["id"], sid="conversation-123", flags="--model 'Test Model' --mode plan")
        cmd, updated = mux._command(row)
        args = shlex.split(cmd)
        self.assertEqual(args[args.index("--conversation") + 1], "conversation-123")
        self.assertEqual(args[args.index("--model") + 1], "Test Model")
        settings = json.loads(args[args.index("--settings") + 1])
        self.assertEqual(shlex.split(settings["title"]["command"]), [mux.SCL_BIN, "_agy-status"])
        self.assertNotIn("--session-id", args)
        self.assertNotIn("--continue", args)
        self.assertEqual(updated["sid"], "conversation-123")

    def test_agy_new_session_has_no_resume_flag(self):
        args = shlex.split(mux.agent_cmd(self.agy_row(), False))
        self.assertIn("agy", args)
        self.assertNotIn("--conversation", args)
        self.assertNotIn("--session-id", args)

    def test_agy_idle_reports_do_not_repeat_seen_notification(self):
        row = self.agy_row()
        self.agy_report(row, "idle")
        self.assertEqual(store.get_status(row["id"])["status"], "idle")
        self.agy_report(row, "working")
        self.agy_report(row, "idle")
        st = store.get_status(row["id"])
        self.assertEqual(st["status"], "done")
        store.mark_seen(row["id"], st["ts"])
        self.agy_report(row, "idle")
        self.assertEqual(store.get_status(row["id"])["status"], "idle")
        self.agy_report(row, "working")
        self.agy_report(row, "idle")
        self.assertEqual(store.get_status(row["id"])["status"], "done")
        self.assertEqual(store.get(row["id"])["sid"], "conversation-123")
        self.assertEqual(store.get(row["id"])["title"], "Fix the test")

    def test_agy_confirmation_and_review_are_waiting(self):
        row = self.agy_row()
        for state, extra in (("reviewing", {}), ("working", {"tool_confirmation_pending": True}),
                             ("authenticating", {}), ("error", {})):
            with self.subTest(state=state):
                self.agy_report(row, state, **extra)
                self.assertEqual(store.get_status(row["id"])["status"], "waiting")
        self.agy_report(row, "tool_use")
        self.assertEqual(store.get_status(row["id"])["status"], "working")

    def test_agy_conversation_switch_clears_previous_notification_and_preserves_user_title(self):
        row = self.agy_row()
        store.update(row["id"], title="my name", tsrc="user")
        self.agy_report(row, "working")
        self.agy_report(row, "idle")
        self.agy_report(row, "idle", conversation_id="new-conversation")
        self.assertEqual(store.get_status(row["id"])["status"], "idle")
        self.assertEqual(store.get(row["id"])["sid"], "new-conversation")
        self.assertEqual(store.get(row["id"])["title"], "my name")

    def test_agy_quiet_terminal_does_not_override_reported_working(self):
        row = self.agy_row()
        store.set_status(row["id"], "working", "agy", ts=1)
        store.hooked(row["id"], True)
        pane = {"id": row["id"], "pane": "%7", "dead": False, "active": False,
                "cmd": "agy", "title": "agy", "path": "/repo"}
        with patch.object(mux, "fit_pool"), patch.object(mux, "panes", return_value=[pane]), \
                patch.object(mux, "slot_pane", return_value="%7"), \
                patch.object(mux, "capture_many", return_value={"%7": "quiet screen"}), \
                patch.object(track, "follow"), patch.object(store, "init"), \
                patch.object(mux, "server_up", return_value=True), \
                patch.object(mux, "tmux", return_value=""), \
                patch.object(remote, "code_version", return_value="version"):
            self.s.poll()
            self.s.poll()
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                cli.cmd_dump(None)
        self.assertEqual(store.get_status(row["id"])["status"], "working")
        self.assertIn("\tworking\t", output.getvalue())

    def test_agy_subcommands_and_headless_calls_bypass_tracking(self):
        self.agy_row()
        with patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(sys.stdout, "isatty", return_value=True):
            self.assertEqual(cli._typed_account("agy", []), "gravity")
            for args in (["login"], ["models"], ["server", "start"], ["--prompt=hi"], ["-p", "hi"]):
                self.assertIsNone(cli._typed_account("agy", args))

    def test_agy_cli_routes_to_its_harness(self):
        with patch.object(cli, "cmd_claude", return_value=0) as command:
            cli.main(["agy", "--model", "test"])
        self.assertEqual(command.call_args.args[0].agent, "agy")
        self.assertEqual(command.call_args.args[0].args, ["--model", "test"])

    def test_agy_install_is_discovered_without_replacing_accounts(self):
        with patch.object(store.shutil, "which", return_value="/bin/agy"):
            store.init()
            store.init()
        self.assertEqual(store.agents()["agy"], "agy")
        self.assertEqual(list(store.agents().values()).count("agy"), 1)
        self.assertIn("local", store.accounts())

    def test_hand_started_agy_is_recognized(self):
        self.assertEqual(track.agent_in({"kind": "shell"}, {"pane": "%7", "cmd": "agy"}), "agy")

    def remote_output(self, status="done", ts=100.123456):
        return ("V\t1\tversion\nA\twork\tcodex\n"
                f"S\tabcdef\tproj\twork\tcodex\tchat\t/repo\t{status}\t{ts:.6f}\t0\n")

    def test_open_remote_acknowledges_immediately_without_network(self):
        row = self.remote_done()
        self.s.view, self.s.sel = [row], row["id"]
        with patch.object(mux, "pane_of", return_value={"pane": "%7"}), \
                patch.object(mux, "show"), patch.object(remote, "run") as run:
            self.s.open(True)
        run.assert_not_called()
        self.assertEqual(self.s.status[row["id"]], "idle")
        self.assertEqual(store.pending_seen(row["id"]), 100.123456)
        self.assertTrue(self.s.sync_wake.is_set())

    def test_remote_visit_survives_restart_and_is_sent_to_owner(self):
        row = self.remote_done()
        self.s.acknowledge(row)
        self.s.rts = {}  # a new panel has no in-memory status history
        with patch.object(remote, "run", side_effect=[(0, "", ""),
                (0, self.remote_output("idle"), "")]) as run, \
                patch.object(remote, "code_version", return_value="version"):
            self.s.sync("box")
        self.assertEqual(run.call_args_list[0].args,
                         ("box", ["seen", "abcdef:100.123456"]))
        self.assertIsNone(store.pending_seen(row["id"]))
        self.assertEqual(store.get_status(row["id"])["status"], "idle")
        # Restarting again trusts the owner's already-read state.
        self.s.rts = {}
        with patch.object(remote, "run", return_value=(0, self.remote_output("idle"), "")) as run, \
                patch.object(remote, "code_version", return_value="version"):
            self.s.sync("box")
        run.assert_called_once_with("box", ["dump"])
        self.assertEqual(store.get_status(row["id"])["status"], "idle")

    def test_failed_receipt_retries_without_resurrecting_finished(self):
        row = self.remote_done()
        self.s.acknowledge(row)
        self.s.rts = {}
        with patch.object(remote, "run", side_effect=[(255, "", "connection lost"),
                (0, self.remote_output(), "")]), \
                patch.object(remote, "code_version", return_value="version"):
            self.s.sync("box")
        self.assertEqual(store.get_status(row["id"])["status"], "idle")
        self.assertEqual(store.pending_seen(row["id"]), 100.123456)
        with patch.object(remote, "run", side_effect=[(0, "", ""),
                (0, self.remote_output("idle"), "")]), \
                patch.object(remote, "code_version", return_value="version"):
            self.s.sync("box")
        self.assertIsNone(store.pending_seen(row["id"]))

    def test_pending_old_visit_does_not_hide_new_remote_completion(self):
        row = self.remote_done()
        self.s.acknowledge(row)
        with patch.object(remote, "run", side_effect=[(255, "", "lost"),
                (0, self.remote_output(ts=101.123456), "")]), \
                patch.object(remote, "code_version", return_value="version"):
            self.s.sync("box")
        self.assertEqual(store.get_status(row["id"])["status"], "done")
        self.assertEqual(store.get_status(row["id"])["ts"], 101.123456)

    def test_visit_from_another_panel_updates_same_timestamp(self):
        row = self.remote_done()
        with patch.object(remote, "run", side_effect=[
                (0, self.remote_output(), ""), (0, self.remote_output("idle"), "")]), \
                patch.object(remote, "code_version", return_value="version"):
            self.s.sync("box")
            self.assertEqual(store.get_status(row["id"])["status"], "done")
            self.s.sync("box")
        self.assertEqual(store.get_status(row["id"])["status"], "idle")

    def test_late_receipt_cannot_clear_newer_event(self):
        for status in ("working", "waiting", "done"):
            with self.subTest(status=status):
                store.set_status("abcdef", "done", ts=100)
                store.set_status("abcdef", status, ts=101)
                cli.cmd_seen(argparse.Namespace(visits=["abcdef:100"]))
                self.assertEqual(store.get_status("abcdef")["status"], status)

    def test_seen_command_validates_entire_batch_before_writing(self):
        for invalid in ("abcdef:nan", "abcdef:inf", "abcdef:-1", "../bad:1", "abcdef", "abcdef:bad"):
            with self.subTest(invalid=invalid):
                store.set_status("abcdef", "done", ts=100)
                with self.assertRaises(SystemExit):
                    cli.cmd_seen(argparse.Namespace(visits=["abcdef:100", invalid]))
                self.assertEqual(store.get_status("abcdef")["status"], "done")

    def test_receipt_is_idempotent_and_waiting_stays_visible(self):
        store.set_status("abcdef", "done", ts=100.123456)
        cli.main(["seen", "abcdef:100.123456"])
        cli.main(["seen", "abcdef:100.123456"])
        self.assertEqual(store.get_status("abcdef")["status"], "idle")
        store.set_status("abcdef", "waiting", ts=101)
        cli.main(["seen", "abcdef:101"])
        self.assertEqual(store.get_status("abcdef")["status"], "waiting")

    def test_status_events_are_distinct_within_one_clock_tick(self):
        with patch.object(store.time, "time", return_value=1800000000.123456):
            store.set_status("abcdef", "done")
            first = store.get_status("abcdef")["ts"]
            store.set_status("abcdef", "working")
            store.set_status("abcdef", "done")
            self.assertGreater(store.get_status("abcdef")["ts"], first)
            self.assertFalse(store.mark_seen("abcdef", first))

    def test_sending_old_receipt_preserves_new_pending_visit(self):
        row = self.remote_done()
        self.s.acknowledge(row)
        store.set_status(row["id"], "done", "remote", ts=101)
        self.s.acknowledge(row)
        store.clear_pending_seen(row["id"], 100.123456)
        self.assertEqual(store.pending_seen(row["id"]), 101)

    def test_local_visit_survives_poll_and_remote_dump(self):
        row = store.add(kind="claude", account="local", cwd="/repo", title="chat")
        pane = {"id": row["id"], "pane": "%7", "dead": False, "active": True,
                "cmd": "claude", "title": "chat", "path": "/repo"}
        store.set_status(row["id"], "done", ts=100.123456)
        with patch.object(mux, "fit_pool"), patch.object(mux, "panes", return_value=[pane]), \
                patch.object(mux, "slot_pane", return_value="%7"), \
                patch.object(mux, "capture_many", return_value={"%7": "idle prompt"}), \
                patch.object(track, "follow"), patch.object(store, "init"), \
                patch.object(mux, "server_up", return_value=True), \
                patch.object(mux, "tmux", return_value=""), \
                patch.object(remote, "code_version", return_value="version"):
            self.s.poll()
            self.assertEqual(self.s.status[row["id"]], "idle")
            pane["active"] = False
            self.s.poll()
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                cli.cmd_dump(None)
        self.assertIn("\tidle\t100.123456\t", output.getvalue())
        self.assertIsNone(store.pending_seen(row["id"]))

    def test_remote_completion_while_focused_is_acknowledged_by_poll(self):
        row = self.remote_done()
        pane = {"id": row["id"], "pane": "%7", "dead": False, "active": True}
        with patch.object(mux, "fit_pool"), patch.object(mux, "panes", return_value=[pane]), \
                patch.object(mux, "slot_pane", return_value="%7"), \
                patch.object(mux, "capture_many", return_value={}):
            self.s.poll()
        self.assertEqual(store.get_status(row["id"])["status"], "idle")
        self.assertEqual(store.pending_seen(row["id"]), 100.123456)


    # -- status races and false completions --------------------------------
    def early_report(self, row, verb, pane="%9"):
        """tmux stand-in: the agent reports "working" before `verb` returns."""
        def tmux(*args, check=False):
            if args and args[0] == verb:
                store.hooked(row["id"], True)
                store.set_status(row["id"], "working", "hook")
                return pane
            return ""
        return tmux

    def test_spawn_keeps_report_made_while_starting(self):
        row = store.add(kind="codex", account="local-code", cwd=self.tmp.name, title="new chat")
        store.set_status(row["id"], "done", ts=50)  # the previous process's state
        with patch.object(mux, "tmux", side_effect=self.early_report(row, "new-window")):
            self.assertEqual(mux.spawn(row), "%9")
        self.assertEqual(store.get_status(row["id"])["status"], "working")
        self.assertTrue(store.hooked(row["id"]))

    def test_switch_account_keeps_report_made_while_respawning(self):
        store.add_account("local2", "/tmp/claude2", "claude")
        row = store.add(kind="claude", account="local", cwd=self.tmp.name, title="chat",
                        sid="11111111-1111-1111-1111-111111111111")
        store.set_status(row["id"], "done", ts=50)
        pane = {"id": row["id"], "pane": "%9"}
        with patch.object(mux, "pane_of", return_value=pane), \
                patch.object(mux, "tmux", side_effect=self.early_report(row, "respawn-pane")):
            self.assertEqual(mux.switch_account(row["id"], "local2"), "")
        self.assertEqual(store.get_status(row["id"])["status"], "working")
        self.assertTrue(store.hooked(row["id"]))

    def watch(self, row, screen, cmd="codex", active=False):
        """Poll the panel twice and run the remote dump over one screen."""
        pane = {"id": row["id"], "pane": "%7", "dead": False, "active": active,
                "cmd": cmd, "title": "chat", "path": "/repo"}
        with patch.object(mux, "fit_pool"), patch.object(mux, "panes", return_value=[pane]), \
                patch.object(mux, "slot_pane", return_value="%7"), \
                patch.object(mux, "capture_many", return_value={"%7": screen}), \
                patch.object(track, "follow"), patch.object(track, "agent_in", return_value=None), \
                patch.object(store, "init"), \
                patch.object(mux, "server_up", return_value=True), \
                patch.object(mux, "tmux", return_value=""), \
                patch.object(remote, "code_version", return_value="version"):
            self.s.poll()
            self.s.poll()
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                cli.cmd_dump(None)
        return output.getvalue()

    def hook(self, row, event, **fields):
        from scl import hook
        payload = {"hook_event_name": event, "session_id": "s-1", **fields}
        with patch.dict(os.environ, {"SCL_ID": row["id"]}), \
                patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            hook.main()

    def test_hook_working_survives_quiet_screen(self):
        row = store.add(kind="codex", account="local-code", cwd="/repo", title="chat")
        self.hook(row, "UserPromptSubmit", prompt="fix it")
        store.set_status(row["id"], "working", "hook", ts=sidebar.time.time() - 10)
        out = self.watch(row, "• Thinking hard\n› Ask Codex to do anything")
        self.assertEqual(store.get_status(row["id"])["status"], "working")
        self.assertIn("\tworking\t", out)

    def test_hook_working_ends_after_long_silence(self):
        # an interrupted turn sends no Stop; it must not stay busy forever
        row = store.add(kind="codex", account="local-code", cwd="/repo", title="chat")
        store.hooked(row["id"], True)
        store.set_status(row["id"], "working", "hook",
                         ts=sidebar.time.time() - track.TOLD_QUIET - 5)
        self.watch(row, "› Ask Codex to do anything")
        self.assertEqual(store.get_status(row["id"])["status"], "done")

    def test_screen_working_without_hooks_still_finishes(self):
        row = store.add(kind="codex", account="local-code", cwd="/repo", title="chat")
        store.set_status(row["id"], "working", "screen", ts=sidebar.time.time() - 10)
        self.watch(row, "› Ask Codex to do anything")
        self.assertEqual(store.get_status(row["id"])["status"], "done")

    def test_terminal_tab_codex_with_tall_footer_stays_working(self):
        # landvalue: codex typed into a terminal tab, no hooks, Codex 0.179 layout
        row = store.add(kind="shell", account="-", cwd="/repo", title="term repo")
        store.set_status(row["id"], "idle", "scl", ts=sidebar.time.time() - 30)
        screen = (Path(__file__).parent / "screens" / "codex_working_tall.txt").read_text()
        screen = "\n".join([l for l in screen.splitlines() if l.strip()][-18:])
        out = self.watch(row, screen)
        self.assertEqual(store.get_status(row["id"])["status"], "working")
        self.assertIn("\tworking\t", out)
        store.set_status(row["id"], "working", "screen", ts=sidebar.time.time() - 30)
        self.watch(row, screen)  # a long turn is not "finished" for lack of change
        self.assertEqual(store.get_status(row["id"])["status"], "working")

    def test_local_transitions_working_waiting_working_done_visited(self):
        row = store.add(kind="codex", account="local-code", cwd="/repo", title="chat")
        quiet = "› Ask Codex to do anything"
        self.hook(row, "UserPromptSubmit", prompt="fix it")
        self.watch(row, quiet)
        self.assertEqual(store.get_status(row["id"])["status"], "working")
        self.hook(row, "PermissionRequest", tool_name="Bash")
        self.watch(row, quiet)
        self.assertEqual(store.get_status(row["id"])["status"], "waiting")
        self.hook(row, "PreToolUse", tool_name="Bash")
        self.watch(row, quiet)
        self.assertEqual(store.get_status(row["id"])["status"], "working")
        self.hook(row, "Stop")
        self.watch(row, quiet)
        done = store.get_status(row["id"])
        self.assertEqual(done["status"], "done")
        self.watch(row, quiet, active=True)  # visited
        self.assertEqual(store.get_status(row["id"]), {**done, "status": "idle", "src": "seen"})

    def test_remote_transitions_working_waiting_working_done_visited(self):
        row = store.add(kind="remote", host="box", sid="abcdef", project="box:proj",
                        cwd="/repo", account="work", title="chat", tsrc="auto")
        steps = [("working", 100.5), ("waiting", 101.5), ("working", 102.5), ("done", 103.5)]
        for status, ts in steps:
            with patch.object(remote, "run", return_value=(0, self.remote_output(status, ts=ts), "")), \
                    patch.object(remote, "code_version", return_value="version"):
                self.s.sync("box")
            self.assertEqual(store.get_status(row["id"])["status"], status)
        self.s.acknowledge(row)
        self.assertEqual(store.pending_seen(row["id"]), 103.5)
        with patch.object(remote, "run", side_effect=[(0, "", ""),
                (0, self.remote_output("idle", ts=103.5), "")]), \
                patch.object(remote, "code_version", return_value="version"):
            self.s.sync("box")
        self.assertEqual(store.get_status(row["id"])["status"], "idle")
        self.assertIsNone(store.pending_seen(row["id"]))


class Navigation(unittest.TestCase):
    def test_search_matches_words_across_metadata_and_prefers_title(self):
        items = [{"id": "1", "label": "Other", "detail": "café box Codex"},
                 {"id": "2", "label": "CAFÉ fix", "keywords": "box codex"}]
        self.assertEqual([r["id"] for r in navigation.search(items, "café BOX")], ["2", "1"])
        self.assertEqual(navigation.search(items, "missing"), [])

    def test_history_skips_deleted_visits_and_branches_after_back(self):
        history = navigation.History()
        for id_ in ("a", "b", "c"):
            history.visit(id_)
        self.assertEqual(history.step(-1, {"a", "c"}), "a")
        self.assertEqual(history.step(1, {"a", "c"}), "c")
        self.assertEqual(history.step(-1, {"a", "c"}), "a")
        history.visit("d")
        self.assertIsNone(history.step(1, {"a", "b", "c", "d"}))
        self.assertEqual(history.recent(), ["d", "a"])

    def picker(self, keys, items, size=(16, 80)):
        scr = Mock()
        scr.getmaxyx.return_value = size
        scr.get_wch.side_effect = keys
        with patch.object(popup.theme, "c", return_value=0):
            return popup.Search(scr, "Find", "", True).run(items)

    def test_picker_letters_and_digits_search_instead_of_triggering_actions(self):
        items = [{"id": "a", "label": "Alpha"}, {"id": "b", "label": "job 2"}]
        self.assertEqual(self.picker(["j", "2", "\x7f", "o", "b", " ", "2", "\n"], items), "b")

    def test_picker_no_matches_enter_does_nothing_and_escape_cancels(self):
        self.assertIsNone(self.picker(["z", "\n", "\x1b"], [{"id": "a", "label": "Alpha"}]))
        self.assertIsNone(self.picker(["\n", "\x1b"], []))

    def test_picker_arrows_and_ctrl_u_work_on_narrow_screen(self):
        items = [{"id": "a", "label": "Alpha"}, {"id": "b", "label": "Beta"}]
        self.assertEqual(self.picker(["x", "\x15", curses.KEY_DOWN, "\n"], items, (9, 24)), "b")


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
