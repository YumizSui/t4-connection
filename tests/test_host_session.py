import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('tmux'), 'tmux is required for launcher lifecycle testing')
class HostSession(unittest.TestCase):
    def test_detached_lifecycle_duplicate_and_failure_log(self):
        with tempfile.TemporaryDirectory(prefix='t4-host-') as directory:
            home = Path(directory)
            root = home / 'tool'
            (root / 'lib').mkdir(parents=True)
            (root / 'local').mkdir()
            (home / 'sockets').mkdir()
            shutil.copyfile(ROOT / 'lib/host-session.sh', root / 'lib/host-session.sh')
            starter = root / 'local/t4-start'
            starter.write_text('#!/bin/bash\nprintf "args: %s\\n" "$*"\n'
                               'echo "T4_READY code-server r3n11 8890 123"\n'
                               'sleep 2\necho "test startup failure"\nexit 7\n')
            starter.chmod(0o755)
            (home / '.tmux.conf').write_text('set -g remain-on-exit on\n')
            env = dict(os.environ, HOME=str(home), TMUX_TMPDIR=str(home / 'sockets'))
            env.pop('TMUX', None)

            def run(*args):
                return subprocess.run(['bash', str(root / 'lib/host-session.sh'), *args],
                                      env=env, text=True, capture_output=True, timeout=5)

            try:
                first = run('start', '1', 'code-server')
                self.assertEqual(first.returncode, 0, first.stderr)
                token = first.stdout.strip()
                self.assertRegex(token, r'^run\.[a-zA-Z0-9]+$')
                # The launching client has exited; the detached process still runs.
                self.assertEqual(run('status').returncode, 0)
                duplicate = run('start', '1', 'code-server')
                self.assertNotEqual(duplicate.returncode, 0)
                state = home / '.local/state/t4-connection/launcher'
                self.assertEqual((state / 'latest').read_text().strip(), token)
                self.assertEqual(len(list(state.glob('run.*'))), 1)
                for _ in range(100):
                    if (state / token / 'exit').exists(): break
                    time.sleep(.05)
                self.assertEqual((state / token / 'exit').read_text().strip(), '7')
                for _ in range(30):
                    if run('status').returncode != 0: break
                    time.sleep(.05)
                self.assertNotEqual(run('status').returncode, 0)
                log = run('log')
                self.assertIn('test startup failure', log.stdout)
                self.assertIn('--no-open-browser 1 code-server', log.stdout)
                self.assertNotEqual(run('poll', token).returncode, 0)
            finally:
                # The socket directory is private to this test.
                subprocess.run(['tmux', '-L', 't4-connection-launcher', 'kill-server'],
                               env=env, capture_output=True)


if __name__ == '__main__':
    unittest.main()
