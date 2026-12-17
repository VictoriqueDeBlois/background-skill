"""Isolated queue policy tests; real queue/model/App calls are never made."""
import argparse
import copy
import contextlib
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock
import uuid

SCRIPTS = Path(__file__).resolve().parents[1] / "background-job-continuation/scripts"
sys.path.insert(0, str(SCRIPTS))
bg = importlib.import_module("bgjob")
win = importlib.import_module("windows_app_queue")
processes = importlib.import_module("windows_process")


def record(kind, payload, number=0):
    return {"timestamp": f"2026-11-16T00:00:{number:02d}+00:00", "type": kind, "payload": payload}


def encoded(values):
    return b"".join(json.dumps(v).encode() + b"\n" for v in values)


@contextlib.contextmanager
def database(path):
    db = sqlite3.connect(path)
    try:
        with db:
            yield db
    finally:
        db.close()


class QueuePolicy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="windows-queue-isolated-")
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.sessions = self.home / "sessions"
        self.sessions.mkdir(parents=True)
        self.rollout = self.sessions / "rollout.jsonl"
        self.thread = str(uuid.uuid4())
        self.context = {"turn_id": "original-turn", "cwd": str(self.root), "model": "test-model",
                        "approval_policy": "on-request", "approvals_reviewer": "auto_review",
                        "permission_profile": {"type": "managed", "network": "restricted",
                                               "file_system": {"type": "restricted", "entries": []}}}
        self.base = encoded([record("session_meta", {"id": self.thread}),
                             record("event_msg", {"type": "task_started", "turn_id": "original-turn"}, 1),
                             record("turn_context", self.context, 2)])
        self.rollout.write_bytes(self.base)
        with database(self.home / "state_5.sqlite") as db:
            db.execute("CREATE TABLE threads (id TEXT,rollout_path TEXT,cwd TEXT,model TEXT,model_provider TEXT,approval_mode TEXT,sandbox_policy TEXT,archived INTEGER,source TEXT)")
            db.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?)", (self.thread, str(self.rollout), str(self.root),
                       "test-model", "test-provider", "on-request", json.dumps(self.context["permission_profile"]), 0, "vscode"))
        with database(self.home / "queue_1.sqlite") as db:
            db.execute("CREATE TABLE queued_items (id TEXT,created_at_ms INTEGER,updated_at_ms INTEGER,thread_id TEXT,queue_order INTEGER,payload_json TEXT)")
        (self.home / "config.toml").write_text('model="test-model"\n', encoding="utf-8")
        self.state, _, _ = win.read_state(self.home, self.thread, self.root)
        self.jobdir = self.root / "job"
        self.jobdir.mkdir()
        self.job = {"transport": win.TRANSPORT, "job_id": "isolated-job", "thread_id": self.thread,
                    "cwd": str(self.root), "codex_home": str(self.home), "codex": "never-execute-codex.exe",
                    "scope": "isolated-scope", "lock_root": str(self.root / "locks"),
                    "settings": self.state, "identity": {"owner": {"app": {}, "server": {}}},
                    "command": [sys.executable, "-c", "print('isolated')"], "next_task": "Read results only.",
                    "artifacts": [], "poll_interval": 0.001, "wait_timeout": 0.02,
                    "observe_timeout": 0.02, "rpc_timeout": 0.02}
        bg.atomic(self.jobdir / "job.json", self.job)
        bg.atomic(self.jobdir / "completion.json", {"job_id": self.job["job_id"], "exit_code": 0})
        self.owner = patch.object(win, "owner_unchanged")
        self.owner.start()
        self.hidden = patch.object(win, "hidden_options", return_value={})
        self.hidden.start()

    def tearDown(self):
        self.hidden.stop()
        self.owner.stop()
        self.tmp.cleanup()

    def changed(self, column, value):
        with database(self.home / "state_5.sqlite") as db:
            db.execute(f"UPDATE threads SET {column}=?", (value,))

    def claim(self):
        with patch.object(win.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as dispatch:
            result = win.send_once(self.jobdir, self.job, self.state, self.base)
        self.assertEqual(dispatch.call_count, 1)
        self.assertEqual(result["state"], "queued_unverified")
        return bg.read_json(self.jobdir / "continuation.json")

    def tail(self, claim, complete=True, prompt=None, turn_id="new-turn", trigger="queue", context=None):
        values = [record("event_msg", {"type": "task_started", "turn_id": turn_id,
                   "turn_attribution": {"turn_trigger": trigger}}, 3),
                  record("turn_context", {**(context or self.context), "turn_id": turn_id}, 4),
                  record("response_item", {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": prompt or claim["prompt"]}]}, 5)]
        if complete:
            values.append(record("event_msg", {"type": "task_complete", "turn_id": turn_id}, 6))
        return values

    def test_persisted_complete_profile_read_only_and_idle_not_claimed(self):
        self.assertEqual(self.state["context"]["permission_profile"], self.context["permission_profile"])
        self.assertEqual(self.state["active_recorded_turns"], ["original-turn"])
        self.assertEqual(win.queued(self.home, self.thread), [])

    def test_full_permission_drift_rejected_before_send(self):
        changed = copy.deepcopy(self.context)
        changed["permission_profile"]["network"] = "enabled"
        self.changed("sandbox_policy", json.dumps(changed["permission_profile"]))
        self.rollout.write_bytes(self.base + encoded([record("turn_context", changed, 3)]))
        with self.assertRaises(bg.ConfigurationMismatch), patch.object(win.subprocess, "run") as send:
            win.validate(self.job)
        send.assert_not_called()

    def test_reviewer_drift_rejected(self):
        changed = {**self.context, "approvals_reviewer": "user"}
        self.rollout.write_bytes(self.base + encoded([record("turn_context", changed, 3)]))
        with self.assertRaises(bg.ConfigurationMismatch):
            win.validate(self.job)

    def test_model_provider_drift_rejected(self):
        self.changed("model_provider", "another-provider")
        with self.assertRaises(bg.ConfigurationMismatch):
            win.validate(self.job)

    def test_fork_restored_project_must_still_match_before_queue(self):
        self.job["fork"] = {"project_sha256": None}
        (self.root / ".codex").mkdir()
        (self.root / ".codex/config.toml").write_bytes(b"# external edit")
        with patch.object(win.subprocess, "run") as send:
            with self.assertRaisesRegex(bg.ConfigurationMismatch, "restored baseline"):
                win.validate(self.job)
            send.assert_not_called()

    def test_config_drift_rejected(self):
        (self.home / "config.toml").write_text("model='changed'", encoding="utf-8")
        with self.assertRaises(bg.ConfigurationMismatch):
            win.validate(self.job)

    def test_cli_and_subagent_sources_rejected(self):
        for source in ("cli", '{"subagent":{"parent_thread_id":"parent"}}'):
            self.changed("source", source)
            with self.assertRaises(bg.Boundary):
                win.read_state(self.home, self.thread, self.root)

    def test_original_history_rewrite_rejected(self):
        self.rollout.write_bytes(self.base.replace(b"original-turn", b"rewritten-turn"))
        with self.assertRaises(bg.ConfigurationMismatch):
            win.validate(self.job)

    def test_claim_precedes_queue_and_completion_is_durable(self):
        def send(argv, **kwargs):
            self.assertTrue((self.jobdir / "completion.json").is_file())
            self.assertTrue((self.jobdir / "queue-claim.json").is_file())
            self.assertEqual(argv[1:4], ["queue", "--thread", self.thread])
            return subprocess.CompletedProcess(argv, 0, b"queued", b"")
        with patch.object(win.subprocess, "run", side_effect=send):
            result = win.send_once(self.jobdir, self.job, self.state, self.base)
        self.assertEqual(result["state"], "queued_unverified")
        self.assertEqual(bg.delivery_state(result), "queued_unverified")
        self.assertNotIn("turn_id", result)

    def test_nonzero_queue_exit_is_unknown_not_rejected(self):
        with patch.object(win.subprocess, "run", return_value=subprocess.CompletedProcess([], 7, b"", b"failed after write")):
            result = win.send_once(self.jobdir, self.job, self.state, self.base)
        self.assertEqual(result["state"], "dispatch_outcome_unknown")

    def test_timeout_claim_is_observed_and_never_resent(self):
        with patch.object(win.subprocess, "run", side_effect=subprocess.TimeoutExpired("queue", 1)) as send:
            result = win.send_once(self.jobdir, self.job, self.state, self.base)
            win.send_once(self.jobdir, self.job, self.state, self.base)
            win.monitor(self.jobdir, self.job)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(result["state"], "dispatch_outcome_unknown")

    def test_crash_after_claim_before_continuation_does_not_resend(self):
        claim = self.claim()
        (self.jobdir / "continuation.json").unlink()
        with patch.object(win.subprocess, "run") as send:
            result = win.monitor(self.jobdir, self.job)
        send.assert_not_called()
        self.assertEqual(result["dispatch_id"], claim["dispatch_id"])
        self.assertTrue(result["wait_expired"])

    def test_exact_queue_turn_start_and_completion(self):
        claim = self.claim()
        started = win.observe(self.jobdir, self.job, claim, self.base + encoded(self.tail(claim, complete=False)))
        self.assertEqual(started["state"], "followup_started")
        completed = win.observe(self.jobdir, self.job, started, self.base + encoded(self.tail(claim)))
        self.assertEqual(completed["state"], "followup_completed")
        self.assertEqual(completed["turn_id"], "new-turn")

    def test_partial_final_record_cannot_prove_completion(self):
        claim = self.claim()
        raw = self.base + encoded(self.tail(claim))[:-1]
        self.assertEqual(win.observe(self.jobdir, self.job, claim, raw)["state"], "followup_started")

    def test_queue_empty_or_unrelated_completed_turn_is_not_success(self):
        claim = self.claim()
        values = self.tail(claim, prompt="unrelated prompt")
        result = win.observe(self.jobdir, self.job, claim, self.base + encoded(values))
        self.assertEqual(result["state"], "queued_unverified")

    def test_marker_substring_with_different_prompt_rejected(self):
        claim = self.claim()
        with self.assertRaises(bg.Boundary):
            win.observe(self.jobdir, self.job, claim, self.base + encoded(self.tail(claim, prompt=claim["prompt"] + " extra")))

    def test_duplicate_matching_message_rejected(self):
        claim = self.claim()
        values = self.tail(claim)
        values.insert(3, values[2])
        with self.assertRaises(bg.Boundary):
            win.observe(self.jobdir, self.job, claim, self.base + encoded(values))

    def test_existing_turn_identity_and_composer_trigger_rejected(self):
        claim = self.claim()
        for values in (self.tail(claim, turn_id="original-turn"), self.tail(claim, trigger="composer")):
            with self.assertRaises(bg.Boundary):
                win.observe(self.jobdir, self.job, claim, self.base + encoded(values))

    def test_out_of_order_or_undated_and_duplicate_completion_rejected(self):
        claim = self.claim()
        for mode in ("reversed", "undated", "duplicate"):
            values = self.tail(claim)
            if mode == "reversed":
                values[-1]["timestamp"] = "2026-11-16T00:00:00+00:00"
            elif mode == "undated":
                values[0].pop("timestamp")
            else:
                values.append(copy.deepcopy(values[-1]))
            with self.assertRaises(bg.Boundary):
                win.observe(self.jobdir, self.job, claim, self.base + encoded(values))

    def test_matching_turn_permission_profile_rejected(self):
        claim = self.claim()
        context = {**self.context, "approvals_reviewer": "user"}
        with self.assertRaises(bg.ConfigurationMismatch):
            win.observe(self.jobdir, self.job, claim, self.base + encoded(self.tail(claim, context=context)))

    def test_aborted_turn_never_claimed_completed(self):
        claim = self.claim()
        values = self.tail(claim)
        values.append(record("event_msg", {"type": "turn_aborted", "turn_id": "new-turn"}, 7))
        self.assertEqual(win.observe(self.jobdir, self.job, claim, self.base + encoded(values))["state"], "followup_finished_with_error")

    def test_retirement_blocks_send_but_not_computation_result(self):
        bg.atomic(self.jobdir / "notification.json", {"job_id": self.job["job_id"], "state": "cancelled"})
        with patch.object(win.subprocess, "run") as send:
            self.assertEqual(win.send_once(self.jobdir, self.job, self.state, self.base)["state"], "cancelled")
        send.assert_not_called()
        self.assertTrue((self.jobdir / "completion.json").exists())

    def test_ack_retirement_reports_queued_not_retractable(self):
        self.claim()
        with patch.object(bg, "scope", return_value="isolated-scope"):
            result = bg.control_notification(argparse.Namespace(job_dir=str(self.jobdir), action="ack", reason="handled"))
        self.assertEqual(result["notification"]["state"], "acknowledged")
        self.assertEqual(result["notification"]["delivery_at_retirement"], "queued_unverified")
        with patch.object(win.subprocess, "run") as send:
            win.monitor(self.jobdir, self.job)
        send.assert_not_called()

    def test_workflow_replacement_blocks_old_dispatch(self):
        self.job["workflow"] = {"id": "workflow", "generation": 1}
        bg.atomic(bg.workflow_path(self.job), {"job_id": "replacement", "generation": 2})
        with patch.object(win.subprocess, "run") as send:
            self.assertEqual(win.monitor(self.jobdir, self.job)["state"], "superseded")
        send.assert_not_called()

    def test_other_queued_item_blocks_new_send(self):
        with database(self.home / "queue_1.sqlite") as db:
            db.execute("INSERT INTO queued_items VALUES ('other',1,1,?,1,NULL)", (self.thread,))
        with patch.object(win.subprocess, "run") as send:
            result = win.monitor(self.jobdir, self.job)
        send.assert_not_called()
        self.assertEqual(result["state"], "waiting_queue")

    def backlog(self, intervening=False):
        self.job.update(deep_link_fallback=True, observe_timeout=145, poll_interval=5)
        bg.atomic(self.jobdir / "job.json", self.job)
        self.item = str(uuid.uuid4())
        self.receipt = f"Queued message {self.item} for thread {self.thread}.\r\n".encode()
        self.raw = self.base + encoded([record("event_msg", {"type": "task_complete", "turn_id": "original-turn"}, 3)])
        if intervening:
            self.raw += encoded(self.tail({}, prompt="prior interaction", turn_id="prior"))
        self.rollout.write_bytes(self.raw)
        self.current = win.validate(self.job)[0]
        with patch.object(win.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, self.receipt, b"")) as cli:
            self.sent = win.send_once(self.jobdir, self.job, self.current, self.raw)
            cli.assert_called_once()
        self.assertEqual(self.sent["queue_item_id"], self.item)
        self.payload = json.dumps({"UserInput": {"content": [{"type": "text", "text": self.sent["prompt"],
                                                              "text_elements": []}], "client_id": "test"}})
        self.queue_sql("INSERT INTO queued_items VALUES (?,1,1,?,1,?)", self.item, self.thread, self.payload)
        self.clock = Mock()
        self.clock.monotonic.return_value = 0
        self.clock.sleep.side_effect = self.tick
        self.link = self.jobdir / "deep-link.json"

    def queue_sql(self, sql, *params):
        with database(self.home / "queue_1.sqlite") as db:
            db.execute(sql, params)

    def tick(self, seconds):
        self.clock.monotonic.return_value += seconds

    def poll(self, stamp, previous=None, **changes):
        self.clock.monotonic.return_value = stamp
        return win.check_backlog(self.jobdir, self.job, {**self.sent, **changes},
                                 self.current, self.raw, previous, 145)

    def test_deep_link_after_120s_once_then_only_exact_queue_turn_proves_success(self):
        self.backlog(intervening=True)
        def launch(thread):
            self.assertEqual(thread, self.thread)
            self.assertEqual(self.clock.monotonic(), 120)
            self.assertEqual(bg.read_json(self.link)["state"], "outcome_unknown")
            self.assertEqual(bg.read_json(self.jobdir / "continuation.json")["state"], "queued_unverified")
            self.queue_sql("DELETE FROM queued_items")
            self.rollout.write_bytes(self.raw + encoded(self.tail(self.sent)))
        with patch.object(win, "time", self.clock), patch.object(win, "open_chat", side_effect=launch) as opened, \
                patch.object(win.subprocess, "run") as send:
            result = win.monitor(self.jobdir, self.job)
            self.assertEqual(result["state"], "followup_completed")
            self.assertTrue(result["prompt_verified"])
            win.monitor(self.jobdir, self.job)
            opened.assert_called_once_with(self.thread)
            send.assert_not_called()
        status = bg.status(argparse.Namespace(job_dir=str(self.jobdir)))
        self.assertEqual(status["deep_link"]["state"], "open_requested")
        self.assertTrue(status["deep_link_fallback"])

    def test_deep_link_failure_or_crash_cannot_repeat_on_recovery(self):
        self.backlog()
        with patch.object(win, "time", self.clock), patch.object(win, "open_chat", side_effect=OSError("shell")) as opened, \
                patch.object(win.subprocess, "run") as send:
            result = win.monitor(self.jobdir, self.job)
            self.assertTrue(result["wait_expired"])
            self.assertEqual(result["state"], "queued_unverified")
            self.assertEqual(bg.read_json(self.link)["state"], "open_failed")
            win.monitor(self.jobdir, self.job)
            bg.atomic(self.link, {"state": "outcome_unknown"})
            win.monitor(self.jobdir, self.job)
            opened.assert_called_once()
            send.assert_not_called()

    def test_deep_link_recovery_restarts_clock_and_short_observation_never_opens(self):
        self.backlog()
        self.job["observe_timeout"] = 95
        with patch.object(win, "time", self.clock), patch.object(win, "open_chat") as opened:
            for _ in range(2):
                self.assertTrue(win.monitor(self.jobdir, self.job)["wait_expired"])
            opened.assert_not_called()
        self.assertFalse(self.link.exists())

    def test_deep_link_invalid_payload_never_obscures_queue_receipt(self):
        self.backlog()
        self.queue_sql("UPDATE queued_items SET payload_json='invalid json'")
        with patch.object(win, "time", self.clock), patch.object(win, "open_chat") as opened:
            self.assertEqual(win.monitor(self.jobdir, self.job)["state"], "queued_unverified")
            opened.assert_not_called()

    def test_deep_link_final_check_respects_observation_deadline(self):
        self.backlog()
        write = bg.atomic
        def slow_write(path, data):
            write(path, data)
            if path == self.link and data["state"] == "outcome_unknown":
                self.tick(26)
        with patch.object(win, "time", self.clock), patch.object(win, "open_chat") as opened, \
                patch.object(bg, "atomic", side_effect=slow_write):
            win.monitor(self.jobdir, self.job)
            opened.assert_not_called()
            self.assertEqual(bg.read_json(self.link)["state"], "suppressed")

    def test_deep_link_requires_sole_exact_item_and_no_sampling_gap(self):
        self.backlog()
        with patch.object(win, "time", self.clock), patch.object(win, "open_chat") as opened:
            sample = self.poll(0)
            self.assertEqual(self.poll(119, sample)[1], 119)
            self.queue_sql("UPDATE queued_items SET updated_at_ms=2")
            self.assertEqual(self.poll(10, sample)[1], 10)
            self.queue_sql("INSERT INTO queued_items VALUES ('other',1,1,?,2,NULL)", self.thread)
            self.assertIsNone(self.poll(20, sample))
            self.queue_sql("DELETE FROM queued_items WHERE id='other'")
            self.queue_sql("UPDATE queued_items SET payload_json=?", self.payload.replace("Read results", "Edited"))
            self.assertIsNone(self.poll(25, sample))
            self.queue_sql("UPDATE queued_items SET payload_json=?,id='wrong'", self.payload)
            self.assertIsNone(self.poll(26, sample))
            self.queue_sql("DELETE FROM queued_items")
            self.assertIsNone(self.poll(27, sample))
            opened.assert_not_called()

    def test_deep_link_never_for_legacy_disabled_active_or_ambiguous_cases(self):
        self.backlog()
        with patch.object(win, "time", self.clock), patch.object(win, "open_chat") as opened:
            for flags in ({"queue_cli_exit_code": 1}, {"queue_item_id": None}, {"turn_id": "some-turn"},
                          {"state": "completion_status_unverified"}, {"prompt_verified": True}):
                self.assertIsNone(self.poll(0, **flags))
            for changed in ({"active_recorded_turns": ["busy"]}, {"context_turn_id": "other"}):
                with patch.dict(self.current, changed):
                    self.assertIsNone(self.poll(0))
            self.job["deep_link_fallback"] = False
            self.assertIsNone(self.poll(0))
            del self.job["deep_link_fallback"]
            self.assertIsNone(self.poll(0))
            opened.assert_not_called()

    def test_deep_link_rechecks_retirement_ownership_and_receipt_at_threshold(self):
        self.backlog()
        with patch.object(win, "time", self.clock), patch.object(win, "open_chat") as opened:
            sample = None
            for stamp in range(0, 120, 20):
                sample = self.poll(stamp, sample)
            for state in ("cancelled", "acknowledged"):
                bg.atomic(self.jobdir / "notification.json", {"job_id": self.job["job_id"], "state": state})
                self.assertIsNone(self.poll(120, sample))
            (self.jobdir / "notification.json").unlink()
            with patch.dict(self.job, {"workflow": {"id": "fixture", "generation": 1}}):
                bg.atomic(bg.workflow_path(self.job), {"job_id": "replacement", "generation": 2})
                self.assertIsNone(self.poll(120, sample))
            with patch.object(win, "setup_cancelled", return_value=True):
                self.assertIsNone(self.poll(120, sample))
            (self.jobdir / "queue.stdout.log").write_bytes(self.receipt * 2)
            self.assertIsNone(self.poll(120, sample))
            self.assertFalse(self.link.exists())
            (self.jobdir / "queue.stdout.log").write_bytes(self.receipt)
            with patch.object(win, "owner_unchanged", side_effect=bg.ConfigurationMismatch("new owner")):
                with self.assertRaises(bg.ConfigurationMismatch):
                    self.poll(120, sample)
            opened.assert_not_called()

    def test_deep_link_rechecks_after_durable_claim_before_open(self):
        self.backlog()
        write = bg.atomic
        def consumed(path, data):
            write(path, data)
            if path == self.link and data["state"] == "outcome_unknown":
                self.queue_sql("DELETE FROM queued_items")
        with patch.object(win, "time", self.clock), patch.object(win, "open_chat") as opened, \
                patch.object(bg, "atomic", side_effect=consumed):
            win.monitor(self.jobdir, self.job)
            opened.assert_not_called()
            self.assertEqual(bg.read_json(self.link)["state"], "suppressed")

    def test_deep_link_receipt_and_url_are_bound_to_canonical_target(self):
        self.backlog()
        for bad in (b"", self.receipt * 2, self.receipt.replace(self.thread.encode(), self.item.encode()),
                    self.receipt.replace(self.item.encode(), b"-"*36)):
            self.assertIsNone(win.receipt_id(bad, self.thread))
        with patch.object(win, "require_windows"), patch.object(os, "startfile", create=True) as shell:
            win.open_chat(self.thread)
            with self.assertRaises(ValueError):
                win.open_chat(self.thread + "?other")
            shell.assert_called_once_with("codex://threads/" + self.thread)

    def test_recover_missing_completion_never_computes(self):
        (self.jobdir / "completion.json").unlink()
        with patch.object(win, "require_windows"), patch.object(win, "start_worker") as start:
            result = win.recover(argparse.Namespace(job_dir=str(self.jobdir)), self.jobdir, self.job)
        start.assert_not_called()
        self.assertEqual(result["continuation"]["state"], "job_execution_unverified")

    def test_recover_uses_observe_only_worker(self):
        self.claim()
        with patch.object(win, "require_windows"), patch.object(win, "start_worker", return_value={}) as start:
            win.recover(argparse.Namespace(job_dir=str(self.jobdir)), self.jobdir, self.job)
        self.assertTrue(start.call_args.kwargs["recovery"])

    def test_computation_record_write_failure_waits_for_started_child(self):
        (self.jobdir / "completion.json").unlink()
        real_atomic = bg.atomic
        waited = []
        child = Mock(pid=123)
        child.wait.side_effect = lambda: waited.append(True) or 9
        def atomic(path, data):
            if Path(path).name == "execution.json" and data.get("state") == "running":
                raise OSError("simulated sharing failure")
            if Path(path).name == "completion.json":
                self.assertTrue(waited)
            return real_atomic(path, data)
        with patch.object(bg, "atomic", side_effect=atomic), patch.object(win.subprocess, "Popen", return_value=child):
            win.computation(self.jobdir, self.job)
        self.assertEqual(bg.read_json(self.jobdir / "completion.json")["exit_code"], 9)

    def test_computation_execution_claim_prevents_rerun(self):
        (self.jobdir / "completion.json").unlink()
        bg.atomic(self.jobdir / "execution.json", {"state": "starting"})
        with patch.object(win.subprocess, "Popen") as compute:
            win.computation(self.jobdir, self.job)
        compute.assert_not_called()

    def test_binding_rejects_foreign_thread_and_linux_options(self):
        base = argparse.Namespace(thread=self.thread, cwd=str(self.root), socket=None, app_pid=None, codex="codex")
        with patch.object(win, "require_windows"), patch.dict(os.environ, {"CODEX_THREAD_ID": str(uuid.uuid4())}):
            with self.assertRaises(bg.Boundary):
                win.binding(base)
        base.socket = "ignored.sock"
        with patch.object(win, "require_windows"), self.assertRaises(bg.Boundary):
            win.binding(base)

    def test_empty_or_unknown_profiles_and_empty_effective_settings_fail_closed(self):
        for key, value in (("permission_profile", {}), ("permission_profile", {"type": "unknown"}),
                           ("permission_profile", {**self.context["permission_profile"], "network": {}}),
                           ("model", ""), ("approval_policy", None), ("approvals_reviewer", " ")):
            with self.assertRaises(bg.ConfigurationMismatch):
                win.context_settings({**self.context, key: value})

    def test_recover_does_not_hold_worker_lock_while_starting_child(self):
        def start(jobdir, job, recovery=False):
            self.assertFalse(bg.worker_running(jobdir))
            self.assertTrue(recovery)
            return {"started": True}
        with patch.object(win, "require_windows"), patch.object(win, "start_worker", side_effect=start):
            self.assertTrue(win.recover(argparse.Namespace(job_dir=str(self.jobdir)), self.jobdir, self.job)["started"])

    def test_child_exit_before_ack_cancels_setup_and_recover_cannot_revive(self):
        child = Mock(pid=321)
        child.poll.return_value = 1
        with patch.object(win, "require_windows"), patch.object(win.subprocess, "Popen", return_value=child):
            with self.assertRaises(bg.Boundary):
                win.start_worker(self.jobdir, self.job)
        self.assertTrue(win.setup_cancelled(self.jobdir))
        with patch.object(win, "require_windows"), self.assertRaises(bg.Boundary):
            win.recover(argparse.Namespace(job_dir=str(self.jobdir)), self.jobdir, self.job)

    def test_setup_cancel_blocks_computation_and_queue_boundaries(self):
        (self.jobdir / "completion.json").unlink()
        win.cancel_setup(self.jobdir, self.jobdir / "gate.json")
        with patch.object(win.subprocess, "Popen") as compute, patch.object(win.subprocess, "run") as send:
            win.computation(self.jobdir, self.job)
            win.send_once(self.jobdir, self.job, self.state, self.base)
        compute.assert_not_called()
        send.assert_not_called()
        self.assertFalse((self.jobdir / "execution.json").exists())
        self.assertFalse((self.jobdir / "queue-claim.json").exists())

    def test_ready_commit_then_parent_error_blocks_a_late_worker(self):
        real_atomic = bg.atomic
        def fail_after_ready_commit(path, value):
            real_atomic(path, value)
            if Path(path).name.startswith("ready-") and Path(path).name.endswith(".json"):
                raise OSError("simulated error immediately after ready replace")
        child = Mock(pid=321)
        child.poll.return_value = None
        with patch.object(win, "require_windows"), patch.object(win.subprocess, "Popen", return_value=child), patch.object(bg, "atomic", side_effect=fail_after_ready_commit):
            with self.assertRaises(OSError):
                win.start_worker(self.jobdir, self.job)
        cancel = bg.read_json(self.jobdir / "setup-cancelled.json")
        args = argparse.Namespace(job_dir=str(self.jobdir), gate=cancel["gate"], recover_only=False)
        with patch.object(win, "require_windows"), patch.object(bg, "scope", return_value=self.job["scope"]), patch.object(win, "computation") as compute:
            with self.assertRaises(bg.Boundary):
                win.worker(args)
        compute.assert_not_called()

    def test_child_exits_during_proceed_write_is_not_successful_start(self):
        real_atomic = bg.atomic
        child = Mock(pid=321)
        child.poll.return_value = None
        def delayed_release(path, value):
            real_atomic(path, value)
            path = Path(path)
            if path.name.startswith("ready-") and path.name.endswith(".json"):
                real_atomic(path.with_name(path.name + ".ack"),
                            {"pid": child.pid, "scope": self.job["scope"]})
            elif path.name.endswith(".proceed"):
                # Child timed out/exited during fsync/replace of the release.
                child.poll.return_value = 1
        with patch.object(win, "require_windows"), patch.object(win.subprocess, "Popen", return_value=child), patch.object(bg, "atomic", side_effect=delayed_release):
            with self.assertRaisesRegex(bg.Boundary, "confirming final release"):
                win.start_worker(self.jobdir, self.job)
        self.assertTrue(win.setup_cancelled(self.jobdir))

    def test_setup_cancel_after_worker_initial_checks_blocks_both_boundaries(self):
        for recovering in (False, True):
            with self.subTest(recovering=recovering):
                jobdir = self.root / ("late-cancel-monitor" if recovering else "late-cancel-compute")
                jobdir.mkdir()
                bg.atomic(jobdir / "job.json", self.job)
                if recovering:
                    bg.atomic(jobdir / "completion.json", {"job_id": self.job["job_id"], "exit_code": 0})
                gate = jobdir / "ready-fixture.json"
                bg.atomic(gate, {"ready": True})
                bg.atomic(gate.with_name(gate.name + ".proceed"), {"ready": True})
                entered, release = threading.Event(), threading.Event()
                name = "monitor" if recovering else "computation"
                actual = getattr(win, name)
                def pause_before_boundary(directory, job):
                    entered.set()
                    self.assertTrue(release.wait(5))
                    return actual(directory, job)
                args = argparse.Namespace(job_dir=str(jobdir), gate=str(gate), recover_only=recovering)
                with patch.object(win, "require_windows"), patch.object(bg, "scope", return_value=self.job["scope"]), patch.object(win, name, side_effect=pause_before_boundary), patch.object(win.subprocess, "Popen") as compute, patch.object(win.subprocess, "run") as send, ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(win.worker, args)
                    try:
                        self.assertTrue(entered.wait(5))
                        self.assertTrue(gate.with_name(gate.name + ".started").exists())
                        win.cancel_setup(jobdir, gate)
                    finally:
                        release.set()
                    future.result(timeout=5)
                compute.assert_not_called()
                send.assert_not_called()
                self.assertFalse((jobdir / "execution.json").exists())
                self.assertFalse((jobdir / "queue-claim.json").exists())
                self.assertEqual(bg.read_json(jobdir / "continuation.json")["state"], "setup_cancelled")

    def test_cancel_waits_for_send_boundary_then_monitor_retires(self):
        entered, release = threading.Event(), threading.Event()
        def send(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return subprocess.CompletedProcess([], 0, b"", b"")
        args = argparse.Namespace(job_dir=str(self.jobdir), action="cancel-notification", reason="stop")
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(win.subprocess, "run", side_effect=send) as dispatch, patch.object(bg, "scope", return_value="isolated-scope"):
            monitor = pool.submit(win.monitor, self.jobdir, self.job)
            self.assertTrue(entered.wait(5))
            control = pool.submit(bg.control_notification, args)
            time.sleep(0.05)
            self.assertFalse(control.done())
            release.set()
            result = control.result(timeout=5)
            monitor.result(timeout=5)
        self.assertEqual(dispatch.call_count, 1)
        self.assertEqual(result["notification"]["state"], "cancelled")
        self.assertEqual(result["notification"]["delivery_at_retirement"], "queued_unverified")

    def test_native_transport_refuses_non_windows(self):
        if os.name != "nt":
            with self.assertRaises(bg.Boundary):
                win.require_windows()


class ProcessOwnership(unittest.TestCase):
    def test_repeated_app_mcp_launch_overrides_preserve_transport(self):
        argv = ["codex.exe", "-c", "a=1", "app-server", "--analytics-default-enabled", "-c", "b=2",
                "--plugin-mcp-launch-cwd", "plugin", "server", "C:/a b",
                "--mcp-launch-cwd", "one", "C:/app/one.exe", "C:/app",
                "--mcp-launch-cwd", "two", "C:/app/two.exe", "C:/app"]
        self.assertEqual(processes.server_transport(argv), "stdio://")
        self.assertEqual(processes.server_transport(argv + ["--listen", "off"]), "off")
        self.assertIsNone(processes.server_transport(argv + ["proxy"]))
        with self.assertRaises(processes.ProcessBoundary):
            processes.server_transport(argv + ["--stdio", "--listen=stdio://"])

    def test_mcp_overrides_do_not_hide_unknown_options_or_missing_values(self):
        for flag in ("--plugin-mcp-launch-cwd", "--mcp-launch-cwd"):
            for values in ([], ["a"], ["a", "b"], ["a", "b", ""], ["a", "--listen", "off"],
                           ["a", "b", "--stdio"], ["a", "b", "C:/app", "--unknown"]):
                with self.subTest(flag=flag, values=values), self.assertRaises(processes.ProcessBoundary):
                    processes.server_transport(["codex.exe", "app-server", flag, *values])

    def fixture(self, nested=False):
        app = {"pid": 10, "created_ticks": 100, "executable": str(Path("OpenAI.Codex_fixture/app/ChatGPT.exe").resolve()), "user_sid_digest": "same"}
        server = {"pid": 20, "parent_pid": 10, "created_ticks": 200,
                  "executable": str(Path("OpenAI.Codex_fixture/app/resources/codex.exe").resolve()),
                  "user_sid_digest": "same", "transport": "stdio://"}
        rows = [{"pid": 10, "parent_pid": 0, "name": "ChatGPT.exe"},
                {"pid": 20, "parent_pid": 10, "name": "codex.exe"},
                {"pid": os.getpid(), "parent_pid": 30 if nested else 20, "name": "python.exe"}]
        if nested:
            rows.append({"pid": 30, "parent_pid": 20, "name": "codex.exe"})
        inspector = Mock()
        inspector.processes.return_value = rows
        inspector.identity.return_value = app
        return app, server, inspector

    def test_direct_original_app_server_ancestry(self):
        app, server, inspector = self.fixture()
        with patch.object(win, "app_server_identity", return_value=server):
            self.assertEqual(win.original_owner(inspector=inspector), {"app": app, "server": server})

    def test_nested_cli_process_ancestry_rejected(self):
        _, _, inspector = self.fixture(nested=True)
        with self.assertRaises(bg.Boundary):
            win.original_owner(inspector=inspector)

    def test_wrong_explicit_app_pid_rejected(self):
        _, server, inspector = self.fixture()
        with patch.object(win, "app_server_identity", return_value=server), self.assertRaises(bg.Boundary):
            win.original_owner(app_pid=999, inspector=inspector)

    def test_pid_reuse_or_server_restart_rejected(self):
        app, server, inspector = self.fixture()
        inspector.identity.return_value = {**app, "created_ticks": app["created_ticks"] + 1}
        with self.assertRaises(bg.ConfigurationMismatch):
            win.owner_unchanged({"app": app, "server": server}, inspector)


@unittest.skipUnless(os.name == "nt", "native Win32 primitives require Windows")
class NativeWindows(unittest.TestCase):
    def test_real_same_user_process_creation_identity(self):
        inspector = processes.NativeProcessInspector()
        identity = inspector.identity(os.getpid())
        self.assertEqual(identity["pid"], os.getpid())
        self.assertGreater(identity["created_ticks"], 0)
        self.assertTrue(identity["user_sid_digest"])
        self.assertEqual(inspector.identity(os.getpid()), identity)

    def test_native_lock_contention_from_separate_process(self):
        with tempfile.TemporaryDirectory() as root:
            lock_path = Path(root) / "native.lock"
            code = "import sys; sys.path.insert(0,sys.argv[1]); import bgjob; from pathlib import Path\ntry:\n with bgjob.lock(Path(sys.argv[2]),blocking=False): pass\nexcept bgjob.Boundary:\n sys.exit(23)\n"
            with bg.lock(lock_path):
                child = subprocess.run([sys.executable, "-c", code, str(SCRIPTS), str(lock_path)], capture_output=True)
                self.assertEqual(child.returncode, 23, child.stderr.decode("utf-8", "replace"))
            self.assertEqual(subprocess.run([sys.executable, "-c", code, str(SCRIPTS), str(lock_path)], capture_output=True).returncode, 0)

    def test_detached_worker_computes_after_launcher_exit_without_queue(self):
        from windows_breakaway import breakaway_denied
        denied = breakaway_denied()
        with tempfile.TemporaryDirectory(prefix="windows-detached-isolated-") as directory:
            root = Path(directory)
            home = root / "home"
            home.mkdir()
            jobdir = root / "job"
            jobdir.mkdir()
            result = root / "result.txt"
            launcher_exited = root / "launcher-exited"
            compute_code = ("import time; from pathlib import Path\n"
                            f"gate=Path({str(launcher_exited)!r})\n"
                            "deadline=time.monotonic()+10\n"
                            "while not gate.exists() and time.monotonic()<deadline: time.sleep(0.02)\n"
                            "assert gate.exists(), 'launcher did not release fixture'\n"
                            f"Path({str(result)!r}).write_text('finished-after-launcher')\n")
            job = {"version": bg.VERSION, "transport": win.TRANSPORT, "job_id": "detached-isolated",
                   "scope": bg.scope(str(home)), "codex_home": str(home), "cwd": str(root),
                   "command": [sys.executable, "-c", compute_code],
                   "artifacts": [str(result)], "thread_id": str(uuid.uuid4()), "lock_root": str(root / "locks"),
                   "wait_timeout": 5, "poll_interval": 0.01, "observe_timeout": 5, "rpc_timeout": 1}
            bg.atomic(jobdir / "job.json", job)
            bg.atomic(jobdir / "notification.json", {"job_id": job["job_id"], "state": "cancelled"})
            # The worker runs computation, then sees durable cancellation BEFORE any
            # identity/history/queue operation. There is no Codex executable in this job.
            code = ("import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
                    "import bgjob; w=bgjob.windows(); j=Path(sys.argv[2])\n"
                    "try: w.start_worker(j,bgjob.read_json(j/'job.json'))\n"
                    "except PermissionError as exc:\n"
                    " if exc.winerror == 5: sys.exit(25)\n"
                    " raise\n")
            launcher = subprocess.run([sys.executable, "-c", code, str(SCRIPTS), str(jobdir)], capture_output=True)
            if denied:
                self.assertEqual(launcher.returncode, 25, launcher.stderr.decode("utf-8", "replace"))
                self.assertTrue(win.setup_cancelled(jobdir))
                self.assertEqual(bg.read_json(jobdir / "continuation.json")["state"], "setup_cancelled")
                for name in ("detached.json", "execution.json", "completion.json", "queue-claim.json"):
                    self.assertFalse((jobdir / name).exists())
                self.assertFalse(result.exists())
                self.skipTest("Host denies CREATE_BREAKAWAY_FROM_JOB. Safe cancellation verified, worker lifetime unavailable.")
            self.assertEqual(launcher.returncode, 0, launcher.stderr.decode("utf-8", "replace"))
            # The worker releases its lock before Python flushes stdout and closes
            # the redirected logs. Wait for the exact process before temp cleanup.
            import _winapi
            pid = bg.read_json(jobdir / "detached.json")["pid"]
            handle = _winapi.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            try:
                launcher_exited.write_text("launcher has exited")
                self.assertEqual(_winapi.WaitForSingleObject(handle, 15000), _winapi.WAIT_OBJECT_0)
            finally:
                _winapi.CloseHandle(handle)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and not (jobdir / "completion.json").exists():
                time.sleep(0.05)
            self.assertTrue((jobdir / "completion.json").exists(), (jobdir / "worker.stderr.log").read_text(encoding="utf-8"))
            self.assertEqual(bg.read_json(jobdir / "completion.json")["exit_code"], 0)
            self.assertEqual(result.read_text(), "finished-after-launcher")
            self.assertFalse((jobdir / "queue-claim.json").exists())
            self.assertFalse(bg.worker_running(jobdir))
            self.assertEqual((jobdir / "worker.stderr.log").read_text(encoding="utf-8"), "")
            self.assertIn('"state": "cancelled"', (jobdir / "worker.stdout.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
