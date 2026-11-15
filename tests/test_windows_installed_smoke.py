"""Acceptance evidence counterexamples; no App, queue, or model calls."""
import copy
import contextlib
import importlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
smoke = importlib.import_module('windows_installed_smoke')
sampler = importlib.import_module('windows_installed_sampler')


class Evidence(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='installed-skill-evidence-')
        self.root = Path(self.temporary.name)
        self.config = {'schema': 1, 'mode': 'hidden-interval', 'marker': 'fresh-acceptance-marker',
                       'thread_id': 'thread', 'output': str(self.root), 'created_at_epoch': 100,
                       'expires_at_epoch': time.time() + 60, 'hidden_seconds': 180,
                       'fresh_seconds': 1.5, 'max_gap_seconds': 3, 'initial_state': 'hidden'}
        self.result = {'marker': self.config['marker'], 'thread_id': 'thread',
                       'expires_at_epoch': self.config['expires_at_epoch'], 'runs': 1,
                       'a': 987654321, 'b': 123456789, 'c': 987, 'modulus': 1000003,
                       'computed_at_epoch': time.time()}

    def tearDown(self):
        self.temporary.cleanup()

    def test_atomic_retries_transient_windows_reader_conflict(self):
        target = self.root / 'status.json'
        smoke.atomic(target, {'seq': 1})
        replace = smoke.os.replace
        conflict = PermissionError('reader holds file')
        conflict.winerror = 5
        with patch.object(smoke.os, 'replace', side_effect=[conflict, None]) as call:
            # Keep the second call real, to prove the complete record replaces it.
            call.side_effect = lambda src, dst: replace(src, dst) if call.call_count > 1 else (_ for _ in ()).throw(conflict)
            smoke.atomic(target, {'seq': 2})
        self.assertEqual(call.call_count, 2)
        self.assertEqual(smoke.read(target), {'seq': 2})
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_atomic_persistent_windows_conflict_fails_and_preserves_previous(self):
        target = self.root / 'status.json'
        smoke.atomic(target, {'seq': 1})
        conflict = PermissionError('reader holds file')
        conflict.winerror = 32
        with patch.object(smoke.os, 'replace', side_effect=conflict), patch.object(smoke.time, 'monotonic', side_effect=[0, 1]):
            with self.assertRaises(PermissionError):
                smoke.atomic(target, {'seq': 2})
        self.assertEqual(smoke.read(target), {'seq': 1})
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_atomic_does_not_retry_unrecognized_permission_failure(self):
        with patch.object(smoke.os, 'replace', side_effect=PermissionError('not a Windows sharing error')) as call:
            with self.assertRaises(PermissionError):
                smoke.atomic(self.root / 'status.json', {'seq': 1})
        self.assertEqual(call.call_count, 1)

    def samples(self):
        return [{'marker': self.config['marker'], 'seq': index + 1, 'mono': index,
                 'epoch': 1000 + index, 'valid': True, 'identity_verified': True,
                 'hidden': True} for index in range(190)]

    def test_complete_hidden_coverage_and_bracketing(self):
        coverage = smoke.sample_coverage(self.config, self.samples(), 1000, 1188.2)
        self.assertEqual(coverage['first_seq'], 1)
        self.assertEqual(coverage['last_seq'], 190)
        self.assertEqual(coverage['maximum_mono_gap'], 1)

    def test_missing_sequence_gap_not_hidden_by_duration(self):
        rows = self.samples()
        del rows[17]
        with self.assertRaises(smoke.Failure):
            smoke.sample_coverage(self.config, rows, 1000, 1188)

    def test_visible_or_bad_identity_anywhere_in_180_second_gate_fails(self):
        for field in ('hidden', 'valid', 'identity_verified'):
            rows = self.samples()
            rows[15][field] = False
            with self.subTest(field=field), self.assertRaises(smoke.Failure):
                smoke.sample_coverage(self.config, rows, 1000, 1188)

    def test_large_monotonic_gap_and_reversed_wall_clock_fail(self):
        for field in ('mono', 'epoch'):
            rows = self.samples()
            rows[15][field] += 10
            with self.subTest(field=field), self.assertRaises(smoke.Failure):
                smoke.sample_coverage(self.config, rows, 1000, 1188)

    def test_missing_post_completion_sample_is_not_success(self):
        with self.assertRaises(smoke.Failure):
            smoke.sample_coverage(self.config, self.samples(), 1000, 1190)

    def test_marker_mismatch_or_reversed_interval_fails(self):
        rows = self.samples()
        rows[12]['marker'] = 'old-test-marker'
        with self.assertRaises(smoke.Failure):
            smoke.sample_coverage(self.config, rows, 1000, 1188)
        with self.assertRaises(smoke.Failure):
            smoke.sample_coverage(self.config, self.samples(), 1188, 1000)

    def status(self):
        return {'marker': self.config['marker'], 'valid': True, 'identity_verified': True,
                'hidden': True, 'mono': 200, 'hidden_since_mono': 0}

    def test_hidden_gate_requires_duration_and_fresh_native_status(self):
        self.assertTrue(smoke.hidden_ready(self.config, self.status(), 200.5))
        self.assertFalse(smoke.hidden_ready(self.config, {**self.status(), 'hidden_since_mono': 25}, 200.5))
        with self.assertRaises(smoke.Failure):
            smoke.hidden_ready(self.config, self.status(), 202)

    def test_future_status_and_missing_identity_fail_closed(self):
        with self.assertRaises(smoke.Failure):
            smoke.fresh_status(self.config, self.status(), 199)
        with self.assertRaises(smoke.Failure):
            smoke.fresh_status(self.config, {**self.status(), 'identity_verified': False}, 200)

    def test_real_integer_answer_and_exact_completion_job(self):
        expected = (987654321 * 123456789 + 987) % 1000003
        self.assertEqual(smoke.verify_result(self.config, self.result, {'job_id': 'job', 'exit_code': 0}, {'job_id': 'job'}), expected)
        for result in ({**self.result, 'a': True}, {**self.result, 'runs': 2}, {**self.result, 'runs': True}, {**self.result, 'modulus': 17}):
            with self.assertRaises(smoke.Failure):
                smoke.verify_result(self.config, result)
        with self.assertRaises(smoke.Failure):
            smoke.verify_result(self.config, self.result, {'job_id': 'other', 'exit_code': 0}, {'job_id': 'job'})

    def test_receipt_cannot_use_another_answer_or_old_marker(self):
        receipt = {'marker': self.config['marker'], 'thread_id': 'thread', 'runs': 1,
                   'answer': smoke.verify_result(self.config, self.result), 'completion_job_id': 'job',
                   'verified_at_epoch': time.time(), 'helper_version': '2.3.0'}
        self.assertEqual(smoke.verify_receipt(self.config, receipt, self.result, {'job_id': 'job'}), receipt['answer'])
        for field, value in (('answer', receipt['answer'] + 1), ('marker', 'old-marker'),
                             ('helper_version', '2.2.0'), ('verified_at_epoch', self.config['expires_at_epoch'] + 1)):
            with self.subTest(field=field), self.assertRaises(smoke.Failure):
                smoke.verify_receipt(self.config, {**receipt, field: value}, self.result, {'job_id': 'job'})

    def test_expired_or_cancelled_acceptance_cannot_compute(self):
        fake_bg = Mock()
        fake_bg.lock.side_effect = lambda *a, **kw: contextlib.nullcontext()
        for config in ({**self.config, 'expires_at_epoch': time.time() - 1}, self.config):
            if config is self.config:
                smoke.atomic(self.root / 'cancel.json', {'marker': config['marker']})
            smoke.atomic(self.root / 'config.json', config)
            with patch.object(smoke, 'installed', return_value=(fake_bg, Mock())), patch.object(smoke.secrets, 'randbelow') as random:
                with self.assertRaises(smoke.Failure):
                    smoke.compute(Mock(config=str(self.root / 'config.json')))
            random.assert_not_called()
            self.assertFalse((self.root / 'compute-claim.json').exists())

    def test_optional_finalizer_timeout_does_not_change_acceptance_report_or_retry(self):
        config = {**self.config, 'optional_finalizer': ['never-run-actual-command']}
        report = smoke.write_report(config, {'state': 'passed', 'final': True})
        with patch.object(smoke.subprocess, 'run', side_effect=subprocess.TimeoutExpired('fixture', 1)) as call:
            smoke.finalize_once(config, report)
            smoke.finalize_once(config, report)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(smoke.read(self.root / 'report.json')['state'], 'passed')
        self.assertIn('error', smoke.read(self.root / 'finalizer-status.json'))

    def test_second_observer_start_does_not_cancel_the_first_attempt(self):
        smoke.atomic(self.root / 'config.json', self.config)
        smoke.atomic(self.root / 'observers-start-claim.json', {'marker': self.config['marker']})
        with patch.object(smoke, 'installed', return_value=(Mock(), Mock())), patch.object(smoke, 'check_install'), patch.object(smoke.subprocess, 'Popen') as popen:
            with self.assertRaises(smoke.Failure):
                smoke.start(Mock(config=str(self.root / 'config.json')))
        popen.assert_not_called()
        self.assertFalse((self.root / 'cancel.json').exists())

    def test_evidence_timestamps_require_timezone(self):
        with self.assertRaises(smoke.Failure):
            smoke.epoch('2026-11-16T00:00:00')
        self.assertEqual(smoke.epoch('2026-11-16T00:00:00Z'), smoke.epoch('2026-11-16T08:00:00+08:00'))

    def test_job_cannot_redefine_prepare_settings_after_launch(self):
        baseline = {'saved': {'model': 'original'}, 'context': {'permission_profile': {'full': 'object'}},
                    'config_sha256': 'original-config', 'rollout_size': 100, 'context_turn_id': 'prepare-turn'}
        config = {**self.config, 'doctor': {'codex_home': 'home', 'owner': {'app': {'pid': 1}}, 'settings': baseline}}
        job = {'thread_id': 'thread', 'transport': 'windows-app-queue', 'codex_home': 'home',
               'identity': {'owner': config['doctor']['owner']},
               'settings': {**copy.deepcopy(baseline), 'rollout_size': 200, 'context_turn_id': 'new-turn'}}
        smoke.verify_job(config, job)  # Growing history is expected.
        for key in ('saved', 'context', 'config_sha256'):
            changed = copy.deepcopy(job)
            changed['settings'][key] = 'changed'
            with self.subTest(key=key), self.assertRaises(smoke.Failure):
                smoke.verify_job(config, changed)

    def handling(self):
        point = time.time()
        receipt = {'marker': self.config['marker'], 'thread_id': 'thread', 'runs': 1,
                   'answer': smoke.verify_result(self.config, self.result), 'completion_job_id': 'job',
                   'verified_at_epoch': point, 'helper_version': '2.3.0'}
        times = {'task_started': point - 2, 'task_complete': point + 2}
        notification = {'job_id': 'job', 'state': 'acknowledged',
                        'at': smoke.dt.datetime.fromtimestamp(point + 1, smoke.dt.timezone.utc).isoformat()}
        return receipt, notification, times

    def test_receipt_and_ack_are_anchored_to_the_exact_matched_turn(self):
        receipt, notification, times = self.handling()
        self.assertEqual(smoke.verify_handling(self.config, receipt, self.result, {'job_id': 'job'}, notification, times), receipt['answer'])
        for field, value in (('verified_at_epoch', times['task_started'] - 1), ('verified_at_epoch', times['task_complete'] + 1)):
            with self.subTest(value=value), self.assertRaises(smoke.Failure):
                smoke.verify_handling(self.config, {**receipt, field: value}, self.result, {'job_id': 'job'}, notification, times)
        for ack_point in (times['task_started'] - 1, receipt['verified_at_epoch'] - 1, times['task_complete'] + 1):
            ack = {**notification, 'at': smoke.dt.datetime.fromtimestamp(ack_point, smoke.dt.timezone.utc).isoformat()}
            with self.subTest(ack_point=ack_point), self.assertRaises(smoke.Failure):
                smoke.verify_handling(self.config, receipt, self.result, {'job_id': 'job'}, ack, times)
        with self.assertRaises(smoke.Failure):
            smoke.verify_handling(self.config, receipt, self.result, {'job_id': 'job'}, {**notification, 'job_id': 'another-job'}, times)


class CancellationIntegration(unittest.TestCase):
    """Only local helper control files are touched; real dispatch is forbidden."""
    def setUp(self):
        Evidence.setUp(self)
        scripts = TESTS.parent / 'background-job-continuation/scripts'
        sys.path.insert(0, str(scripts))
        self.bg = importlib.import_module('bgjob')
        self.win = self.bg.windows()
        self.jobdir = self.root / 'job'
        self.jobdir.mkdir()
        self.config['doctor'] = {'codex_home': str(self.root / 'home'), 'owner': {'app': {'pid': 1}, 'server': {'pid': 2}}}
        self.config['close_wait_seconds'] = 480
        self.job = {'job_id': 'only-this-job', 'thread_id': 'thread', 'transport': 'windows-app-queue',
                    'codex_home': self.config['doctor']['codex_home'], 'cwd': str(self.root), 'scope': 'isolated-scope',
                    'identity': {'owner': self.config['doctor']['owner']}}
        smoke.atomic(self.jobdir / 'job.json', self.job)
        self.patches = [patch.object(smoke, 'installed', return_value=(self.bg, self.win)),
                        patch.object(self.bg, 'scope', return_value='isolated-scope')]
        for guard in self.patches:
            guard.start()

    def tearDown(self):
        for guard in reversed(self.patches):
            guard.stop()
        Evidence.tearDown(self)

    def test_compute_expiry_retires_notification_before_failed_child_returns(self):
        self.config['expires_at_epoch'] = time.time() - 1
        smoke.atomic(self.root / 'config.json', self.config)
        with self.assertRaises(smoke.Failure):
            smoke.compute(Mock(config=str(self.root / 'config.json')))
        self.assertEqual(smoke.read(self.jobdir / 'notification.json')['state'], 'cancelled')
        self.assertTrue(smoke.read(self.root / 'notification-retirement.json')['notification_retired'])
        with patch.object(self.win.subprocess, 'run') as dispatch:
            result = self.win.send_once(self.jobdir, self.job, {}, b'')
        dispatch.assert_not_called()
        self.assertEqual(result['state'], 'cancelled')

    def test_sampler_failure_retires_notification_before_helper_sees_nonzero_exit(self):
        smoke.atomic(self.root / 'config.json', self.config)
        with self.assertRaises(smoke.Failure):
            smoke.compute(Mock(config=str(self.root / 'config.json')))
        self.assertTrue(self.bg.retired(self.jobdir, self.job))
        self.assertFalse((self.root / 'compute-claim.json').exists())

    def test_retirement_keeps_already_queued_or_unknown_evidence(self):
        for record, expected in (({'dispatch_id': 'attempt'}, 'dispatch_outcome_unknown'),
                                 ({'dispatch_id': 'attempt', 'queue_cli_exit_code': 0}, 'queued_unverified')):
            (self.jobdir / 'notification.json').unlink(missing_ok=True)
            smoke.atomic(self.jobdir / 'continuation.json', record)
            result = smoke.cancel(self.config, 'explicit fixture stop')
            self.assertTrue(result['notification_retired'])
            self.assertFalse(result['message_retracted'])
            self.assertEqual(result['delivery'], expected)

    def test_observer_baseline_failure_retires_exact_job_before_stopping_sampler(self):
        baseline = {'saved': {'model': 'original'}, 'context': {'permissions': 'complete'}, 'config_sha256': 'same'}
        self.config['doctor']['settings'] = baseline
        self.job['settings'] = {**baseline, 'saved': {'model': 'changed-before-launch'}}
        smoke.atomic(self.jobdir / 'job.json', self.job)
        smoke.atomic(self.root / 'config.json', self.config)
        smoke.atomic(self.root / 'os-status.json', {'marker': self.config['marker'], 'valid': True,
                     'identity_verified': True, 'mono': time.monotonic()})
        with patch.object(smoke, 'wait_start'), patch.object(smoke, 'check_install'), patch.object(self.win, 'validate') as validate:
            report = smoke.observer(Mock(config=str(self.root / 'config.json')))
        validate.assert_not_called()
        self.assertEqual(report['state'], 'failed')
        self.assertTrue(report['notification_retirement']['notification_retired'])
        self.assertTrue(self.bg.retired(self.jobdir, self.job))
        self.assertTrue((self.root / 'stop-sampler.json').exists())


class NativeWindowPolicy(unittest.TestCase):
    def window(self, **fields):
        return {'hwnd': 100, 'pid': 10, 'window_class': 'Chrome_WidgetWin_1', 'has_title': True,
                'owner': 0, 'visible': False, 'minimized': False, **fields}

    def test_unique_main_requires_same_pid_class_title_and_no_owner(self):
        main = self.window()
        self.assertEqual(sampler.discover_main([main, self.window(hwnd=101, has_title=False)], 10), main)
        with self.assertRaises(sampler.WindowBoundary):
            sampler.discover_main([main, self.window(hwnd=102)], 10)

    def test_descendants_include_all_generations(self):
        rows = [{'pid': 10, 'parent_pid': 0}, {'pid': 20, 'parent_pid': 10},
                {'pid': 30, 'parent_pid': 20}, {'pid': 99, 'parent_pid': 0}]
        self.assertEqual(sampler.descendants(rows, 10), {10, 20, 30})

    def test_visible_same_package_child_blocks_hidden_claim(self):
        main = self.window()
        api = Mock()
        api.state.return_value = main
        api.enumerate.return_value = [main, self.window(hwnd=200, pid=20, visible=True)]
        inspector = Mock()
        inspector.processes.return_value = [{'pid': 10, 'parent_pid': 0}, {'pid': 20, 'parent_pid': 10}]
        inspector.identity.return_value = {'executable': str(Path('/package/app/ChatGPT.exe').resolve())}
        config = {'main_window': main, 'doctor': {'owner': {'app': {'pid': 10, 'executable': str(Path('/package/app/ChatGPT.exe').resolve())}}}}
        observation = sampler.observe(config, api, inspector, Mock())
        self.assertFalse(observation['hidden'])
        self.assertEqual(len(observation['visible_package_windows']), 1)

    def test_main_hwnd_reuse_by_another_pid_fails(self):
        main = self.window()
        api = Mock()
        api.state.return_value = self.window(pid=77)
        with self.assertRaises(sampler.WindowBoundary):
            sampler.observe({'main_window': main, 'doctor': {'owner': {'app': {'pid': 10}}}}, api, Mock(), Mock())


if __name__ == '__main__':
    unittest.main()
