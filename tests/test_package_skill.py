"""The exported skill must run without any files from the source checkout."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class PackagedSkill(unittest.TestCase):
    def test_standalone_export_is_reproducible_and_has_windows_dependencies(self):
        with tempfile.TemporaryDirectory(prefix='bgjob package ') as temporary:
            directory = Path(temporary)
            reports = []
            for name in ('first', 'second'):
                process = subprocess.run(
                    [sys.executable, str(ROOT / 'scripts/package_skill.py'),
                     '--output-dir', str(directory / name)],
                    capture_output=True, text=True, check=True)
                reports.append(json.loads(process.stdout))
            self.assertEqual(reports[0]['sha256'], reports[1]['sha256'])
            with zipfile.ZipFile(reports[0]['archive']) as archive:
                expected = {
                    'SKILL.md', 'agents/openai.yaml', 'LICENSE',
                    'references/protocol.md', 'references/windows-app-queue.md',
                    'scripts/bgjob.py', 'scripts/windows_app_queue.py',
                    'scripts/windows_process.py', 'scripts/windows_fork.py',
                }
                self.assertEqual(set(archive.namelist()),
                                 {'background-job-continuation/' + name for name in expected})
                archive.extractall(directory / 'installed')
            helper = directory / 'installed/background-job-continuation/scripts/bgjob.py'
            process = subprocess.run([sys.executable, str(helper), '--version'],
                                     cwd=directory, capture_output=True, text=True, check=True)
            self.assertEqual(process.stdout.strip(), reports[0]['version'])
            process = subprocess.run([sys.executable, str(helper), 'doctor', '--help'],
                                     cwd=directory, capture_output=True, text=True, check=True)
            self.assertIn('windows-app-queue', process.stdout)
            subprocess.run([sys.executable, str(helper.with_name('windows_fork.py')), 'prepare', '--help'],
                           cwd=directory, capture_output=True, text=True, check=True)
            subprocess.run(
                [sys.executable, '-c',
                 'import sys; sys.path.insert(0, sys.argv[1]); '
                 'import bgjob; bgjob.windows(); import windows_process', str(helper.parent)],
                cwd=directory, capture_output=True, text=True, check=True)


if __name__ == '__main__':
    unittest.main()
