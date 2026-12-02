import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


class StartVia(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        self.env = dict(os.environ, HOME=str(self.home),
                        T4_CONFIG=str(self.home / 'absent'),
                        PATH=f'{self.bin}:/usr/bin:/bin', T4_START_HOURS='20',
                        T4_START_SERVICE='both', T4_OPEN_BROWSER='false')
        self.mock('ssh', r'''
printf '%s\n' "$*" >> "$HOME/ssh.log"
case "$*" in
  *'bash -s -- '*)
    printf '%s' "${REUSE_RESPONSE:-}"
    exit "${REUSE_EXIT:-3}" ;;
  *'host-session.sh" start '*)
    if [[ ${LAUNCH_FAIL:-0} == 1 ]]; then echo duplicate >&2; exit 1; fi
    touch "$HOME/remote-running"; echo run.abcdefgh ;;
  *'host-session.sh" poll '*)
    if [[ ${POLL_FAIL:-0} == 1 ]]; then echo 'launch error details'; exit 1; fi
    if [[ ! -f "$HOME/polled" ]]; then touch "$HOME/polled"; exit; fi
    echo 'T4_READY code-server r3n11 8897 123'
    echo 'T4_READY sshd r3n11 12345 123' ;;
  *' -O check '*) test -f "$HOME/forward" ;;
  *' -N -T -L '*)
    if [[ ${FORWARD_FAIL:-0} == 1 ]]; then exit 9; fi
    echo $$ > "$HOME/forward"
    exec /bin/sleep 30 ;;
  '-G '*) echo 'user testuser' ;;
esac
''')
        self.mock('curl', 'test -f "$HOME/forward" || exit 9; echo 302')
        self.mock('sleep', '/bin/sleep 0.05')
        self.mock('open', 'echo opened > "$HOME/browser"')
        self.mock('xdg-open', 'echo opened > "$HOME/browser"')

    def mock(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/bash\n' + body + '\n')
        path.chmod(0o755)

    def run_cmd(self, *args):
        return subprocess.run([str(ROOT / 'local/t4-start'), *args],
                              env=self.env, capture_output=True, text=True, timeout=10)

    def test_validation_and_dry_run_do_not_connect(self):
        for args in [('--via',), ('--via', ''), ('--via', '-bad'), ('--via', 'a;touch bad'),
                     ('--no-forward',), ('--status',),
                     ('--via', 'host', '--log', '2')]:
            self.assertNotEqual(self.run_cmd(*args).returncode, 0)
        result = self.run_cmd('--via', 'launch-host', '--dry-run', '2', 'both')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('launch-host', result.stdout)
        self.assertIn('start\\ 2\\ both', result.stdout)
        self.assertFalse((self.home / 'ssh.log').exists())

    def test_launch_failure_never_polls_or_forwards(self):
        self.env['LAUNCH_FAIL'] = '1'
        self.assertNotEqual(self.run_cmd('--via', 'host').returncode, 0)
        self.assertNotIn(' poll ', (self.home / 'ssh.log').read_text())
        self.assertFalse((self.home / 'forward').exists())

    def test_no_forward_returns_without_polling(self):
        result = self.run_cmd('--via', 'host', '--no-forward')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(' poll ', (self.home / 'ssh.log').read_text())
        self.assertTrue((self.home / 'remote-running').exists())

    def test_failed_poll_reports_log_without_forwarding(self):
        self.env['POLL_FAIL'] = '1'
        result = self.run_cmd('--via', 'host')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('launch error details', result.stderr)
        self.assertFalse((self.home / 'forward').exists())
        self.assertTrue((self.home / 'remote-running').exists())

    def test_forward_failure_does_not_report_ready(self):
        self.env['FORWARD_FAIL'] = '1'
        result = self.run_cmd('--via', 'host', '1', 'code-server')
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertNotIn('] READY', result.stdout)
        self.assertTrue((self.home / 'remote-running').exists())

    def test_ready_forward_endpoint_and_local_interrupt(self):
        self.env['T4_OPEN_BROWSER'] = 'true'
        with tempfile.TemporaryFile(mode='w+') as output:
            proc = subprocess.Popen([str(ROOT / 'local/t4-start'), '--via', 'host',
                                     '1', 'code-server'], env=self.env,
                                    stdout=output, stderr=output)
            try:
                for _ in range(100):
                    if (self.home / 'browser').exists(): break
                    time.sleep(.05)
                self.assertTrue((self.home / 'browser').exists())
                log = (self.home / 'ssh.log').read_text()
                self.assertGreaterEqual(log.count(' poll '), 2)
                self.assertIn('127.0.0.1:8890:r3n11:8897', log)
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=5)
                output.seek(0)
                text = output.read()
                self.assertIn('] READY (elapsed:', text)
                self.assertIn('Job 123', text)
                self.assertTrue((self.home / 'remote-running').exists())
                pid = int((self.home / 'forward').read_text())
                with self.assertRaises(ProcessLookupError): os.kill(pid, 0)
                self.assertNotIn('kill-session', log)
            finally:
                if proc.poll() is None:
                    proc.terminate(); proc.wait(timeout=5)

    def test_inspection_does_not_launch(self):
        for action in ('status', 'log', 'attach'):
            result = self.run_cmd('--via', 'host', '--' + action)
            self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.home / 'ssh.log').read_text()
        self.assertNotIn(' start ', log)
        self.assertIn('-t ', log)

    def test_sshd_updates_local_config_without_forwarding(self):
        result = self.run_cmd('--via', 'host', '1', 'sshd')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Job 123', result.stdout)
        self.assertIn('Host t4-compute', (self.home / '.ssh/config').read_text())
        self.assertFalse((self.home / 'forward').exists())
        self.assertTrue((self.home / 'remote-running').exists())

    def test_existing_allocation_never_contacts_launch_host(self):
        self.env.update(REUSE_RESPONSE='T4_ALLOCATION_EXISTS', REUSE_EXIT='0')
        for args in ((), ('--via', 'host'), ('--via', 'host', '--no-forward')):
            result = self.run_cmd(*args)
            self.assertEqual(result.returncode, 0 if '--no-forward' in args else 1)
        log = (self.home / 'ssh.log').read_text()
        self.assertNotIn('host-session.sh', log)
        self.assertNotIn('iqrsh', log)
        self.assertFalse((self.home / 'remote-running').exists())

    def test_terminating_allocation_reports_wait_without_launch_or_forward(self):
        self.env.update(REUSE_RESPONSE='T4_ALLOCATION_TERMINATING', REUSE_EXIT='0')
        for args in ((), ('--via', 'host'), ('--via', 'host', '--no-forward')):
            result = self.run_cmd(*args)
            self.assertEqual(result.returncode, 1)
            self.assertIn('allocation is terminating', result.stdout)
            self.assertIn('Wait until the job disappears', result.stderr)
            self.assertNotIn('start the requested services', result.stderr)
        log = (self.home / 'ssh.log').read_text()
        self.assertNotIn('host-session.sh', log)
        self.assertNotIn('iqrsh', log)
        self.assertFalse((self.home / 'remote-running').exists())
        self.assertFalse((self.home / 'forward').exists())

    def test_reuse_query_failure_and_invalid_response_never_launch(self):
        for response, status in (('', '1'), ('invalid', '0'),
                                 ('T4_READY code-server r3n11 8897 123', '0'),
                                 ('T4_READY code-server r3n11 8897 123\nT4_READY sshd r3n11 12345 999', '0')):
            self.env.update(REUSE_RESPONSE=response, REUSE_EXIT=status)
            for args in ((), ('--via', 'host')):
                self.assertNotEqual(self.run_cmd(*args).returncode, 0)
        self.assertNotIn('host-session.sh', (self.home / 'ssh.log').read_text())

    def test_reuse_both_without_forward_never_contacts_launch_host(self):
        self.env.update(REUSE_RESPONSE='T4_READY code-server r3n11 8897 123\nT4_READY sshd r3n11 12345 123',
                        REUSE_EXIT='0')
        result = self.run_cmd('--via', 'host', '--no-forward')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Host t4-compute', (self.home / '.ssh/config').read_text())
        log = (self.home / 'ssh.log').read_text()
        self.assertNotIn('host-session.sh', log)
        self.assertFalse((self.home / 'forward').exists())

    def test_reuse_sshd_direct_and_via_updates_config_without_launch(self):
        self.env.update(REUSE_RESPONSE='T4_READY sshd r3n11 12345 123', REUSE_EXIT='0')
        for args in (('1', 'sshd'), ('--via', 'host', '1', 'sshd')):
            result = self.run_cmd(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('Job 123', result.stdout)
        self.assertIn('Host t4-compute', (self.home / '.ssh/config').read_text())
        log = (self.home / 'ssh.log').read_text()
        self.assertNotIn('host-session.sh', log)
        self.assertNotIn('iqrsh', log)

    def test_reused_service_forwarding_direct_and_via(self):
        self.env.update(REUSE_RESPONSE='T4_READY code-server r3n11 8897 123', REUSE_EXIT='0',
                        T4_OPEN_BROWSER='true')
        for args in (('1', 'code-server'), ('--via', 'host', '1', 'code-server')):
            with self.subTest(args=args), tempfile.TemporaryFile(mode='w+') as output:
                browser = self.home / 'browser'
                if browser.exists(): browser.unlink()
                proc = subprocess.Popen([str(ROOT / 'local/t4-start'), *args], env=self.env,
                                        stdout=output, stderr=output)
                try:
                    for _ in range(100):
                        if browser.exists(): break
                        time.sleep(.05)
                    self.assertTrue(browser.exists())
                    log = (self.home / 'ssh.log').read_text()
                    self.assertIn('127.0.0.1:8890:r3n11:8897', log)
                    self.assertNotIn('host-session.sh', log)
                    self.assertNotIn('iqrsh', log)
                    proc.send_signal(signal.SIGINT)
                    proc.wait(timeout=5)
                    pid = int((self.home / 'forward').read_text())
                    with self.assertRaises(ProcessLookupError): os.kill(pid, 0)
                finally:
                    if proc.poll() is None:
                        proc.terminate(); proc.wait(timeout=5)

    def test_force_skips_reuse_and_inspection_does_not_query_scheduler(self):
        result = self.run_cmd('--via', 'host', '--force', '--no-forward')
        self.assertEqual(result.returncode, 0, result.stderr)
        for action in ('--status', '--log', '--attach'):
            self.assertEqual(self.run_cmd('--via', 'host', action).returncode, 0)
        self.assertNotIn('bash -s --', (self.home / 'ssh.log').read_text())


if __name__ == '__main__':
    unittest.main()
