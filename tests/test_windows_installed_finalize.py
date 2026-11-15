import copy
from pathlib import Path
import tempfile
import unittest

import windows_installed_finalize as finalizer


class Finalization(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='bgjob-finalize-')
        self.root = Path(self.temporary.name)
        self.config = {'marker': 'new-marker', 'thread_id': 'private-thread-id', 'output': str(self.root),
                       'created_at_epoch': 100, 'expires_at_epoch': 1000,
                       'install': {'source_commit': 'fixture', 'files': [None] * 8},
                       'hidden_seconds': 180, 'initial_state': 'hidden'}
        self.report = {key: True for key in finalizer.PROOFS}
        self.report.update(final=True, state='passed', marker='new-marker', thread_id='private-thread-id',
                           close_to_reopen_validated=False, turn_times={'task_started': 400, 'task_complete': 500},
                           coverage={'first_seq': 1, 'last_seq': 441, 'samples': 441,
                                     'maximum_mono_gap': 0.5, 'hidden_seconds_before_computation': 180,
                                     'first_epoch': 290, 'last_epoch': 510, 'first_mono': 1000, 'last_mono': 1220})

    def tearDown(self):
        self.temporary.cleanup()

    def test_sanitized_candidate_only_in_the_run_directory(self):
        result = finalizer.publish(self.config, self.report)
        self.assertTrue(result['exported'])
        target = self.root / 'public-record.md'
        self.assertEqual(Path(result['record']), target)
        self.assertNotIn('private-thread-id', target.read_text(encoding='utf-8'))
        self.assertNotIn('new-marker', target.read_text(encoding='utf-8'))
        self.assertEqual(list(self.root.iterdir()), [target])

    def test_existing_summary_is_never_overwritten(self):
        target = self.root / 'public-record.md'
        target.write_text('User annotations', encoding='utf-8')
        with self.assertRaises(FileExistsError):
            finalizer.publish(self.config, self.report)
        self.assertEqual(target.read_text(), 'User annotations')

    def test_missing_proof_or_coverage_cannot_publish_a_pass(self):
        for field in ('followup_completed', 'coverage'):
            report = copy.deepcopy(self.report)
            report.pop(field)
            with self.subTest(field=field), self.assertRaises(ValueError):
                finalizer.publish(self.config, report)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_short_gate_bad_gap_and_invalid_counts_are_rejected(self):
        for key, value in (('hidden_seconds_before_computation', 179), ('maximum_mono_gap', 3.01),
                           ('maximum_mono_gap', float('nan')), ('samples', 2), ('first_seq', True),
                           ('last_epoch', 499), ('last_mono', 1179)):
            report = copy.deepcopy(self.report)
            report['coverage'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                finalizer.render(self.config, report)

    def test_failed_without_completion_does_not_imply_turn_finished(self):
        report = {'final': True, 'state': 'failed', 'marker': 'new-marker',
                  'thread_id': 'private-thread-id', 'close_to_reopen_validated': False}
        text = finalizer.render(self.config, report)
        self.assertIn('正常完成尚未证实', text)
        self.assertNotIn('在精确续接 turn 结束后判定', text)


if __name__ == '__main__':
    unittest.main()
