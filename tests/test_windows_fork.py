"""Offline fork tests. No desktop calls, model, real project settings or queue."""
import copy
import datetime as dt
import importlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

SCRIPTS = Path(__file__).resolve().parents[1] / "background-job-continuation/scripts"
sys.path.insert(0, str(SCRIPTS))
bg = importlib.import_module("bgjob")
win = importlib.import_module("windows_app_queue")
fork = importlib.import_module("windows_fork")


class UnixTransport(unittest.TestCase):
    def test_mac_and_linux_go_through_the_same_original_owner_detection(self):
        for platform in ("darwin", "linux"):
            args = bg.parser().parse_args(["doctor", "--cwd", str(SCRIPTS), "--thread", str(uuid.uuid4())])
            with patch.object(sys, "platform", platform), patch.object(bg.os, "name", "posix"), \
                    patch.object(bg, "detect", return_value="verified") as detect, \
                    patch.object(bg, "Path", type(SCRIPTS)), patch.object(bg, "candidates", return_value=[]):
                self.assertEqual(bg.binding(args), "verified")
                detect.assert_called_once()

    def test_tmux_cannot_consume_windows_ticket(self):
        args = bg.parser().parse_args(["launch", "--transport", "tmux", "--fork-ticket", "wrong",
                                       "--job-dir", "unused", "--next-file", "unused"])
        with self.assertRaises(bg.Boundary):
            bg.binding(args)

    def test_tmux_does_not_accept_windows_navigation_option(self):
        args = bg.parser().parse_args(["launch", "--no-deep-link", "--job-dir", "unused", "--next-file", "unused"])
        with self.assertRaisesRegex(bg.Boundary, "windows-app-queue"):
            bg.binding(args)


@unittest.skipIf(sys.version_info < (3, 11), "fork configuration requires tomllib")
class ProjectFork(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "test project"
        self.home = self.root / "home"
        self.project.mkdir()
        self.home.mkdir()
        self.cfg = self.project / ".codex/config.toml"
        self.trust = self.home / "config.toml"
        self.trust.write_text(f'[projects.{json.dumps(str(self.project))}]\ntrust_level="trusted"\n',
                              encoding="utf-8")
        self.parent, self.child = str(uuid.uuid4()), str(uuid.uuid4())
        self.rollout = self.root / "synthetic.jsonl"
        self.meta(self.parent)
        self.env = patch.dict(os.environ, {"CODEX_HOME": str(self.home), "CODEX_THREAD_ID": self.parent})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.scope = patch.object(bg, "scope", return_value="same-host-user")
        self.scope.start()
        self.addCleanup(self.scope.stop)
        self.watch = patch.object(fork, "start_guardian")
        self.guardian = self.watch.start()
        self.addCleanup(self.watch.stop)
        self.policy = {"type": "managed", "network": "restricted",
                       "file_system": {"type": "restricted", "entries": [self.rule(self.project)]}}
        self.identity = {"thread_id": self.parent, "owner": {"app": 1, "server": {"executable": "never-run"}}, "queue_pending": 0,
                         "cwd": win.canonical_path(self.project), "server": "synthetic",
                         "settings": {"config_sha256": "hash", "context_turn_id": "turn",
                                      "context": {"permission_profile": self.policy, "approval_policy": "on-request",
                                                  "model": "fixture", "effort": "high", "approvals_reviewer": "user"},
                                      "saved": {"model_provider": "offline", "rollout_path": str(self.rollout)}}}
        self.target = {**copy.deepcopy(self.identity), "thread_id": self.child}
        self.path = fork.journal(self.project)

    def rule(self, path):
        return {"path": {"type": "path", "path": str(path)}, "access": "write"}

    def meta(self, source, stamp=None):
        stamp = stamp or dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")
        value = {"type": "session_meta", "payload": {"id": self.child, "forked_from_id": source, "timestamp": stamp}}
        self.rollout.write_text(json.dumps(value) + "\n", encoding="utf-8")

    def prepare(self, delay=14400):
        return fork.prepare(self.project, self.identity, delay)["ticket"]

    def test_prepare_cli_default_estimate_and_legacy_override(self):
        for flags, expected in (([], 86400), (["--estimated-secs", "0"], 86400),
                                (["--estimated-secs", "12600"], 99000),
                                (["--estimated-secs", "259200"], 345600), (["--delay-secs", "14400"], 14400)):
            with self.subTest(flags=flags), patch.object(sys, "argv", ["helper", "prepare", *flags]), \
                    patch.object(win, "require_windows"), patch.object(win, "binding", return_value=self.identity), \
                    patch.object(fork, "prepare") as prepare:
                fork.main()
                prepare.assert_called_once_with(Path.cwd().resolve(), self.identity, expected)

    def test_invalid_or_conflicting_delay_rejected_before_preflight(self):
        for flags in (["--estimated-secs", "-1"], ["--estimated-secs", str(2**63-1)],
                      ["--delay-secs", "0"], ["--estimated-secs", "0", "--delay-secs", "10"],
                      ["--delay-secs", "10", "--estimated-secs", "0"]):
            with self.subTest(flags=flags), patch.object(sys, "argv", ["helper", "prepare", *flags]), \
                    patch.object(sys, "stderr", io.StringIO()), patch.object(win, "require_windows"), \
                    patch.object(win, "binding") as binding:
                with self.assertRaises((SystemExit, bg.Boundary)):
                    fork.main()
                binding.assert_not_called()

    def test_larger_existing_delay_survives_24_hour_default(self):
        self.cfg.parent.mkdir()
        original = b"thread_unload_delay_secs = 200000\r\n"
        self.cfg.write_bytes(original)
        result = fork.prepare(self.project, self.identity, fork.DEFAULT_DELAY_SECS)
        self.assertEqual(result["delay"], 200000)
        self.assertEqual(self.cfg.read_bytes(), original)

    def bind(self):
        ticket = self.prepare()
        self.meta(self.parent)
        fork.bind(self.project, ticket, self.child)
        os.environ["CODEX_THREAD_ID"] = self.child
        return ticket

    def test_one_shot_real_launch_boundary_restores_before_starting_worker(self):
        ticket = self.bind()
        self.assertEqual(fork.parse(self.cfg.read_bytes())[fork.KEY], 14400)
        self.guardian.assert_called_once()
        output = self.home / "visualizations/2026/12/17" / self.child
        output.mkdir(parents=True)
        entries = self.target["settings"]["context"]["permission_profile"]["file_system"]["entries"]
        entries.extend([entries[0], self.rule(output)])
        next_task = self.root / "next.txt"
        next_task.write_text("Read only", encoding="utf-8")
        jobdir = self.root / "job"
        args = bg.parser().parse_args(["launch", "--transport", win.TRANSPORT, "--cwd", str(self.project),
            "--fork-ticket", ticket, "--job-dir", str(jobdir), "--next-file", str(next_task), "--", "never-run"])
        def start(directory, job):
            self.assertFalse(self.cfg.parent.exists())
            self.assertEqual(job["thread_id"], self.child)
            self.assertTrue(job["fork"]["parent_verified"])
            self.assertTrue(job["fork"]["model_and_effort_verified"])
            self.assertTrue(job["deep_link_fallback"])
            return {"worker_ready_verified": True}
        with patch.object(win, "binding", return_value=self.target), patch.object(win, "start_worker", side_effect=start) as worker:
            self.assertTrue(bg.launch(args)["worker_ready_verified"])
            with self.assertRaises(bg.Boundary):
                bg.launch(args)
            worker.assert_called_once()
        self.assertEqual(bg.read_json(self.path)["phase"], "consumed")

    def test_prepare_exports_exact_app_launch_parameters(self):
        for effort in ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"):
            with self.subTest(effort=effort):
                self.identity["settings"]["context"]["effort"] = effort
                self.assertEqual(fork.launch_settings(self.identity), {"model": "fixture", "thinking": effort})
        result = fork.prepare(self.project, self.identity, 14400)
        self.assertEqual(result["launch"], {"model": "fixture", "thinking": "ultra"})
        self.assertEqual(bg.read_json(self.path)["launch"], result["launch"])

    def test_missing_or_unsupported_source_settings_never_touch_project(self):
        for key, value in (("model", ""), ("model", None), ("effort", None), ("effort", "default"),
                           ("effort", []), ("effort", "HIGH")):
            with self.subTest(key=key, value=value):
                context = self.identity["settings"]["context"]
                with patch.dict(context, {key: value}), self.assertRaises(bg.Boundary):
                    self.prepare()
                self.assertFalse(self.cfg.parent.exists())
                self.assertFalse(self.path.exists())
                self.guardian.assert_not_called()

    def test_fork_defaults_to_low_instead_of_xhigh_restores_and_stops(self):
        self.identity["settings"]["context"]["effort"] = "xhigh"
        self.target["settings"]["context"]["effort"] = "low"
        ticket = self.bind()
        args = bg.parser().parse_args(["launch", "--transport", win.TRANSPORT, "--fork-ticket", ticket,
            "--job-dir", str(self.root / "job"), "--next-file", "unused", "--", "never-run"])
        with patch.object(win, "binding", return_value=self.target), patch.object(win, "start_worker") as worker:
            with self.assertRaisesRegex(bg.Boundary, "reasoning effort"):
                bg.launch(args)
            worker.assert_not_called()
        self.assertEqual(bg.read_json(self.path)["phase"], "cancelled")
        self.assertFalse(self.cfg.parent.exists())
        self.assertFalse((self.root / "job").exists())

    def test_round_trip_preserves_bytes_and_never_journals_other_config_text(self):
        self.cfg.parent.mkdir()
        for content in (b"", b'# notes\r\n[other]\r\nlabel = "PRIVATE"\r\n',
                        b'thread_unload_delay_secs = 6_0 # custom\n[other]\nlabel="PRIVATE"\n',
                        b'thread_unload_delay_secs = 90000\n'):
            with self.subTest(content=content):
                os.environ["CODEX_THREAD_ID"] = self.parent
                self.cfg.write_bytes(content)
                ticket = self.bind()
                self.assertNotIn("PRIVATE", self.path.read_text())
                self.assertEqual(fork.parse(self.cfg.read_bytes())[fork.KEY], 90000 if b"90000" in content else 14400)
                restored = fork.consume(ticket, self.target)
                self.assertEqual(self.cfg.read_bytes(), content)
                fork.check_restored(self.project, restored)
                self.cfg.write_bytes(content + b"# changed")
                with self.assertRaises(bg.ConfigurationMismatch):
                    fork.check_restored(self.project, restored)

    def test_concurrent_edit_preserved_and_no_second_preparation(self):
        ticket = self.prepare()
        with self.assertRaises(bg.Boundary):
            self.prepare()
        fork.bind(self.project, ticket, self.child)
        os.environ["CODEX_THREAD_ID"] = self.child
        new = b"thread_unload_delay_secs = 300\n# outside edit\n"
        self.cfg.write_bytes(new)
        with self.assertRaises(bg.Boundary):
            fork.consume(ticket, self.target)
        self.assertEqual(self.cfg.read_bytes(), new)

    def test_expiration_removes_only_our_file(self):
        ticket = self.prepare()
        keep = self.cfg.parent / "keep"
        keep.write_text("mine")
        with patch.object(time, "time", return_value=time.time()+fork.TTL+10):
            fork.expire(self.project, ticket)
        self.assertFalse(self.cfg.exists())
        self.assertEqual(keep.read_text(), "mine")
        self.assertEqual(bg.read_json(self.path)["phase"], "expired")

    def test_bad_or_untrusted_config_unchanged(self):
        self.trust.write_text("", encoding="utf8")
        with self.assertRaises(bg.Boundary):
            self.prepare()
        self.assertFalse(self.cfg.parent.exists())
        for raw in (b"bad=(", b"thread_unload_delay_secs=false", b"thread_unload_delay_secs=-1"):
            with self.assertRaises(bg.Boundary):
                fork.patch_delay(raw, 14400)

    def test_custom_user_home_equal_to_project_config_folder_rejected(self):
        self.cfg.parent.mkdir()
        self.cfg.write_bytes(self.trust.read_bytes())
        with patch.dict(os.environ, {"CODEX_HOME": str(self.cfg.parent)}):
            with self.assertRaisesRegex(bg.Boundary, "home-level"):
                self.prepare()
        self.assertEqual(self.cfg.read_bytes(), self.trust.read_bytes())
        self.guardian.assert_not_called()

    def test_another_writer_creates_the_same_contents_before_staging(self):
        other = b"thread_unload_delay_secs = 14400\n"
        def intervene(*_):
            self.cfg.parent.mkdir()
            self.cfg.write_bytes(other)
        self.guardian.side_effect = intervene
        with self.assertRaises(bg.Boundary):
            self.prepare()
        self.assertEqual(self.cfg.read_bytes(), other)

    def test_equivalent_but_replaced_file_is_not_deleted_on_expiry(self):
        ticket = self.prepare()
        original = self.cfg.read_bytes()
        new_file = self.cfg.with_name("external.tmp")
        new_file.write_bytes(original)
        new_file.replace(self.cfg)
        with patch.object(time, "time", return_value=time.time()+fork.TTL+5):
            with self.assertRaises(bg.Boundary):
                fork.expire(self.project, ticket)
        self.assertEqual(self.cfg.read_bytes(), original)

    def test_link_to_unrelated_settings_is_never_changed(self):
        self.cfg.parent.mkdir()
        os.link(self.trust, self.cfg)
        before = self.trust.read_bytes()
        with self.assertRaises(bg.Boundary):
            self.prepare()
        self.assertEqual(self.trust.read_bytes(), before)

    def test_wrong_ticket_or_branch_cannot_claim(self):
        ticket = self.prepare()
        with self.assertRaises(bg.Boundary):
            fork.bind(self.project, ticket, self.parent)
        fork.bind(self.project, ticket, self.child)
        with self.assertRaises(bg.Boundary):
            fork.consume(ticket, self.identity)
        os.environ["CODEX_THREAD_ID"] = self.child
        with self.assertRaises(bg.Boundary):
            fork.consume(uuid.uuid4().hex, self.target)
        self.assertEqual(bg.read_json(self.path)["phase"], "bound")
        self.meta(str(uuid.uuid4()))
        with self.assertRaises(bg.Boundary):
            fork.consume(ticket, self.target)
        self.assertFalse(self.cfg.exists())

    def test_cross_branch_security_changes_block_launch_and_restore(self):
        for drift in ("owner", "queue", "config", "model", "effort", "approval_policy", "approvals_reviewer",
                      "network", "write", "other_visualization", "removed_rule"):
            with self.subTest(drift=drift):
                os.environ["CODEX_THREAD_ID"] = self.parent
                ticket = self.bind()
                target = copy.deepcopy(self.target)
                context = target["settings"]["context"]
                profile = context["permission_profile"]
                if drift == "owner":
                    target["owner"]["app"] = 2
                elif drift == "queue":
                    target["queue_pending"] = 1
                elif drift == "config":
                    target["settings"]["config_sha256"] = "different"
                elif drift == "network":
                    profile["network"] = "enabled"
                elif drift in ("write", "other_visualization"):
                    location = self.root if drift == "write" else self.home / "visualizations/2026/12/17" / self.parent
                    profile["file_system"]["entries"].append(self.rule(location))
                elif drift == "removed_rule":
                    profile["file_system"]["entries"].clear()
                else:
                    context[drift] = "different"
                with self.assertRaises(bg.Boundary):
                    fork.consume(ticket, target)
                self.assertFalse(self.cfg.exists())

    def test_old_sibling_from_same_parent_is_rejected(self):
        ticket = self.bind()
        self.meta(self.parent, "2020-01-01T00:00:00.000Z")
        with self.assertRaisesRegex(bg.Boundary, "not created"):
            fork.consume(ticket, self.target)
        self.assertFalse(self.cfg.exists())

    def test_failure_to_start_expiration_guard_never_leaves_config(self):
        self.guardian.side_effect = OSError("unavailable")
        with self.assertRaises(OSError):
            self.prepare()
        self.assertFalse(self.cfg.parent.exists())
        self.assertEqual(bg.read_json(self.path)["phase"], "cancelled")

    @unittest.skipUnless(os.name == "nt", "Windows detached cleanup")
    def test_detached_expiration_process_restores_temporary_project(self):
        from windows_breakaway import breakaway_denied
        denied = breakaway_denied()
        self.scope.stop()
        self.watch.stop()
        self.cfg.parent.mkdir()
        original = b'# keep\r\nthread_unload_delay_secs = 9 # seconds\r\n'
        self.cfg.write_bytes(original)
        processes = []
        start = fork.start_guardian
        with patch.object(fork, "TTL", 1), patch.object(
                fork, "start_guardian", side_effect=lambda *args: processes.append(start(*args))):
            if denied:
                with self.assertRaises(PermissionError) as error:
                    self.prepare()
                self.assertEqual(error.exception.winerror, 5)
                self.assertEqual(processes, [])
                self.assertEqual(bg.read_json(self.path)["phase"], "cancelled")
                self.assertEqual(self.cfg.read_bytes(), original)
                self.skipTest("Host denies CREATE_BREAKAWAY_FROM_JOB. Original config verified, detached expiry unavailable.")
            self.prepare()
        self.assertEqual(len(processes), 1)
        self.assertEqual(processes[0].wait(timeout=15), 0)
        self.assertEqual(bg.read_json(self.path)["phase"], "expired")
        self.assertEqual(self.cfg.read_bytes(), original)

    def test_after_restore_new_turn_must_not_start_job(self):
        ticket = self.bind()
        other_turn = copy.deepcopy(self.target)
        other_turn["settings"]["context_turn_id"] = "another-turn"
        args = bg.parser().parse_args(["launch", "--transport", win.TRANSPORT, "--fork-ticket", ticket,
            "--job-dir", str(self.root / "job"), "--next-file", "unused", "--", "never-run"])
        with patch.object(win, "binding", side_effect=[self.target, other_turn]), \
                patch.object(win, "start_worker") as worker:
            with self.assertRaises(bg.ConfigurationMismatch):
                bg.launch(args)
            worker.assert_not_called()
        self.assertFalse(self.cfg.exists())
        self.assertEqual(bg.read_json(self.path)["phase"], "consumed")

    def test_empty_explicit_ticket_never_falls_back_to_direct_queue(self):
        self.bind()
        args = bg.parser().parse_args(["launch", "--transport", win.TRANSPORT, "--fork-ticket", "",
            "--job-dir", str(self.root / "job"), "--next-file", "unused", "--", "never-run"])
        with patch.object(win, "binding", return_value=self.target), patch.object(win, "start_worker") as worker:
            with self.assertRaisesRegex(bg.Boundary, "ticket"):
                bg.launch(args)
            worker.assert_not_called()
        self.assertEqual(bg.read_json(self.path)["phase"], "bound")

    def test_direct_queue_keeps_original_chat_without_project_edit(self):
        next_task = self.root / "next.txt"
        next_task.write_text("Read only", encoding="utf-8")
        args = bg.parser().parse_args(["launch", "--transport", win.TRANSPORT, "--cwd", str(self.project), "--no-deep-link",
            "--job-dir", str(self.root / "job"), "--next-file", str(next_task), "--", "never-run"])
        with patch.object(win, "binding", return_value=self.identity), \
                patch.object(win, "start_worker", return_value={}) as worker:
            bg.launch(args)
            job = worker.call_args.args[1]
            self.assertEqual(job["thread_id"], self.parent)
            self.assertNotIn("fork", job)
            self.assertFalse(job["deep_link_fallback"])
        self.assertFalse(self.path.exists())
        self.assertFalse(self.cfg.parent.exists())
