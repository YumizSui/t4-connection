import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Force(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), T4_CONFIG=str(self.home/'absent'),
                        PATH=f'{self.bin}:/usr/bin:/bin')
        self.mock('sleep', 'echo "sleep $*" >> "$HOME/events"')
        self.mock('iqstat', '''echo query >> "$HOME/events"
if [[ ${BAD:-} == yes ]]; then echo error; exit 1; fi
if [[ ${BAD:-} == malformed ]]; then echo unexpected; exit; fi
printf 'job-ID prior name user state\\n--------------------------\\n'
if [[ ! -f "$HOME/deleted" || ${REMAIN:-} == yes ]]; then
  printf '123 0.5 QRLOGIN user r\\n456 0.5 QRLOGIN user qw\\n'
fi''')
        self.mock('iqdel', '''echo "delete $*" >> "$HOME/events"
[[ ${DELETE_FAIL:-} != yes ]] || exit 1
touch "$HOME/deleted"''')
        self.mock('ssh', 'printf "%s\\n" "$@" >> "$HOME/ssh"; exit "${SSH_FAIL:-0}"')

    def mock(self, name, body):
        path = self.bin/name
        path.write_text('#!/bin/bash\n' + body + '\n')
        path.chmod(0o755)

    def run_script(self, name, *args):
        return subprocess.run(['bash', str(ROOT/name), *args], env=self.env,
                              text=True, capture_output=True, timeout=10)

    def test_delete_and_wait(self):
        result = self.run_script('remote/stop-interactive')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.home/'events').read_text().splitlines(),
                         ['query', 'delete 123 456', 'sleep 60', 'query'])

    def test_empty_queue(self):
        (self.home/'deleted').touch()
        self.assertEqual(self.run_script('remote/stop-interactive').returncode, 0)
        self.assertEqual((self.home/'events').read_text(), 'query\n')

    def test_query_errors_never_delete(self):
        for value in ('yes', 'malformed'):
            self.env['BAD'] = value
            self.assertNotEqual(self.run_script('remote/stop-interactive').returncode, 0)
            self.assertFalse((self.home/'deleted').exists())

    def test_delete_failure_and_timeout(self):
        self.env['DELETE_FAIL'] = 'yes'
        self.assertNotEqual(self.run_script('remote/stop-interactive').returncode, 0)
        self.env.pop('DELETE_FAIL')
        (self.home/'events').unlink()
        self.env['REMAIN'] = 'yes'
        result = self.run_script('remote/stop-interactive')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('60 seconds: 123 456', result.stderr)
        self.assertEqual((self.home/'events').read_text().splitlines(),
                         ['query', 'delete 123 456', 'sleep 60', 'query'])

    def test_direct_failure_prevents_launch(self):
        self.env['SSH_FAIL'] = '9'
        result = self.run_script('local/t4-start', '--force', '1', 'sshd')
        self.assertEqual(result.returncode, 9)
        log = (self.home/'ssh').read_text()
        self.assertIn('remote/stop-interactive', log)
        self.assertNotIn('iqrsh', log)
        self.assertIn('"$HOME/', log)

    def test_dry_run_and_inspection(self):
        for args in [('--force', '--dry-run'), ('--via', 'host', '--force', '--dry-run')]:
            result = self.run_script('local/t4-start', *args)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.home/'ssh').exists())
        self.assertNotEqual(self.run_script('local/t4-start', '--via', 'host',
                                           '--force', '--status').returncode, 0)

    def test_via_passes_force(self):
        self.mock('ssh', 'echo "$*" > "$HOME/ssh"; echo run.abcdefgh')
        result = self.run_script('local/t4-start', '--via', 'host', '--force', '--no-forward')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('start 20 both --force', (self.home/'ssh').read_text())

    def test_host_replaces_tmux_only_after_successful_stop(self):
        import shutil
        root = self.home/'tool'
        (root/'lib').mkdir(parents=True)
        shutil.copyfile(ROOT/'lib/host-session.sh', root/'lib/host-session.sh')
        (root/'lib/stop-interactive.sh').write_text(
            'echo stop >> "$HOME/events"; exit "${STOP_FAIL:-0}"\n')
        self.mock('tmux', 'echo "tmux $*" >> "$HOME/events"')
        command = ['bash', str(root/'lib/host-session.sh'), 'start', '1', 'sshd', '--force']
        self.env['STOP_FAIL'] = '1'
        result = subprocess.run(command, env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.home/'events').read_text(), 'stop\n')
        self.env['STOP_FAIL'] = '0'
        result = subprocess.run(command, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout.strip(), r'^run\.[a-zA-Z0-9]+$')
        events = (self.home/'events').read_text()
        self.assertLess(events.index('kill-session'), events.index('new-session'))
