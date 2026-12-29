"""Real OS process retention checks; candidates are rebuilt byte revisions, not released versions."""
import json
import hashlib
import subprocess
import sys
import unittest
import zipfile

from tests.packaging.test_runtime_store import RuntimePair


WORKER = """
import hashlib, os, sys
from pathlib import Path
print(os.getcwd(), flush=True)
for name in sys.stdin:
    print(hashlib.sha256(Path(name.strip()).read_bytes()).hexdigest(), flush=True)
"""


class InflightUpgradeTest(unittest.TestCase):
    def test_real_process_upgrade_rollback_and_cleanup_after_exit(self):
        route = RuntimePair(self)
        backup = route.root / 'offline-backup.zip'
        manifest = json.loads(route.first.read_bytes())
        with zipfile.ZipFile(backup, 'w') as archive:
            archive.write(route.first, 'candidate-manifest.json')
            for row in manifest['artifacts']:
                archive.write(route.first.parent / row['path'], row['path'])
        for host in ('codex', 'claude'):
            with self.subTest(host=host):
                first = route.activate(host, route.first)
                # The child really holds its working directory in the old package.
                # Its readiness handshake avoids timing assumptions and sleeps.
                worker = subprocess.Popen(
                    [sys.executable, '-IB', '-c', WORKER],
                    cwd=first / host, env=route.env, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    self.assertEqual(str(first / host), worker.stdout.readline().strip())
                    def read_original(name):
                        expected = hashlib.sha256((first / host / name).read_bytes()).hexdigest()
                        print(name, file=worker.stdin, flush=True)
                        self.assertEqual(expected, worker.stdout.readline().strip())
                    read_original('product/WORKFLOW.md')
                    self.assertIsNone(worker.poll())
                    second = route.activate(host, route.second)
                    route.resource(host, second)
                    read_original('skills/xy-code-standards/SKILL.md')
                    self.assertTrue(first.exists())
                    rolled = route.cli(host, 'runtime_store.py', 'rollback')
                    self.assertEqual(first.name, rolled['active'])
                    route.resource(host, first)
                    route.activate(host, route.second)
                    options = ('--sha256', second.name, '--backup', backup,
                               '--backup-sha256', first.name)
                    preview = route.cli(host, 'runtime_store.py', 'preview-cleanup', *options)
                    self.assertNotIn(first.name, preview['remove'])
                    self.assertEqual('in_use', preview['keep'][first.name])
                    self.assertIsNone(worker.poll())
                    route.cli(host, 'runtime_store.py', 'verify-upgrade', *options,
                              '--expect-revision', preview['revision'])
                    self.assertTrue(first.exists())
                    read_original('skills/xy-qa-review/SKILL.md')
                finally:
                    worker.communicate(timeout=15)
                    self.assertEqual(0, worker.returncode)
                preview = route.cli(host, 'runtime_store.py', 'preview-cleanup', *options)
                self.assertIn(first.name, preview['remove'], preview)
                route.cli(host, 'runtime_store.py', 'verify-upgrade', *options,
                          '--expect-revision', preview['revision'], native_confirmation=True)
                self.assertFalse(first.exists())
                route.resource(host, second)


if __name__ == '__main__':
    unittest.main()
