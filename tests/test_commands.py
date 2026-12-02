import os
from pathlib import Path
import signal
import socket
import sys
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Commands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), T4_CONFIG=str(self.home/'absent'),
                        PATH=f'{self.bin}:/usr/bin:/bin', LOG=str(self.home/'ssh.log'))
        self.mock('curl', 'printf 302')
        self.mock('open', 'printf "%s\\n" "$*" >> "$HOME/browser.log"')
        self.mock('xdg-open', 'printf "%s\\n" "$*" >> "$HOME/browser.log"')
        self.mock('flock', f'''exec "{sys.executable}" -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX)' ''')
        self.mock('ssh', '''if [[ $1 == -G ]]; then echo 'user testuser'; exit; fi
if [[ $* == *'cat .local/state'* ]]; then
printf '%s\\n' "${TEST_STATE:-r3n11 12345 testuser}"
else
printf '%s\\n' "$@" > "$LOG"
exit "${TEST_SSH_EXIT:-0}"
fi''')

    def mock(self, name, text):
        path = self.bin/name
        if name == 'ssh':
            text = 'if [[ $* == *"bash -s -- "* ]]; then exit 3; fi\n' + text
        path.write_text('#!/bin/bash\n'+text+'\n')
        path.chmod(0o755)

    def run_cmd(self, name, *args):
        return subprocess.run([str(ROOT/name), *args], env=self.env, text=True, capture_output=True)

    def test_forward_isolated_and_loopback(self):
        self.assertEqual(self.run_cmd('local/t4-forward', '9000').returncode, 0)
        args = (self.home/'ssh.log').read_text().splitlines()
        for value in ['none', 'ControlMaster=no', 'ControlPersist=no', 'ExitOnForwardFailure=yes',
                      '127.0.0.1:9000:r3n11:12345', '-N', '-T']:
            self.assertIn(value, args)

    def test_forward_propagates_failure(self):
        self.env['TEST_SSH_EXIT'] = '255'
        self.assertEqual(self.run_cmd('local/t4-forward').returncode, 255)

    def test_state_is_never_executed(self):
        for state in ['r3n11 12345 testuser extra', 'r3n11 12345 testuser\necho bad',
                      '$(touch /tmp/t4-unsafe) 12345 user', 'r3n11 99999 testuser']:
            self.env['TEST_STATE'] = state
            self.assertNotEqual(self.run_cmd('local/t4-shell').returncode, 0)
        self.assertFalse((self.home/'ssh.log').exists())

    def test_shell_uses_state_user_and_port(self):
        self.assertEqual(self.run_cmd('local/t4-shell').returncode, 0)
        self.assertIn('testuser@r3n11', (self.home/'ssh.log').read_text())

    def test_bad_hours_and_dry_run(self):
        for hours in ['0', '25', '999', '1;echo bad']:
            self.assertNotEqual(self.run_cmd('local/t4-start', '--dry-run', hours).returncode, 0)
        self.assertEqual(self.run_cmd('local/t4-start', '--dry-run', '1', 'both').returncode, 0)
        self.assertFalse((self.home/'ssh.log').exists())

    def test_start_configurable_defaults_and_argument_precedence(self):
        self.env.pop('T4_START_HOURS', None)
        self.env.pop('T4_START_SERVICE', None)
        result = self.run_cmd('local/t4-start', '--dry-run')
        self.assertEqual(result.returncode, 0)
        self.assertIn('h_rt=20:00:00', result.stdout)
        self.assertIn('start-session\\ both', result.stdout)
        config = self.home/'start-config'
        config.write_text('T4_START_HOURS=3\nT4_START_SERVICE=both\n')
        self.env['T4_CONFIG'] = str(config)
        for args, hours, service in [((), 3, 'both'), (('2',), 2, 'both'),
                                     (('1', 'sshd'), 1, 'sshd')]:
            result = self.run_cmd('local/t4-start', '--dry-run', *args)
            self.assertEqual(result.returncode, 0)
            self.assertIn(f'h_rt={hours}:00:00', result.stdout)
            self.assertIn('start-session\\ '+service, result.stdout)
        config.write_text('T4_START_HOURS=25\nT4_START_SERVICE=invalid\n')
        self.assertNotEqual(self.run_cmd('local/t4-start', '--dry-run').returncode, 0)
        self.assertEqual(self.run_cmd('local/t4-start', '--dry-run', '1', 'sshd').returncode, 0)
        self.assertFalse((self.home/'ssh.log').exists())

    def test_start_auto_forward_and_failure_keeps_job_alive(self):
        self.mock('ssh', r'''if [[ " $* " == *" -O forward "* ]]; then
    printf '%s\n' "$@" > "$HOME/forward-args"
    exit "${TEST_FORWARD_EXIT:-0}"
fi
printf '%s\n' "$$" > "$HOME/job-pid"
echo 'T4_READY code-server r3n11 8897 123'
exec sleep 30''')
        for status in ('0', '255'):
            with self.subTest(forward_status=status):
                args_file=self.home/'forward-args'
                if args_file.exists(): args_file.unlink()
                self.env['TEST_FORWARD_EXIT']=status
                proc=subprocess.Popen([str(ROOT/'local/t4-start'), '1', 'both'], env=self.env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.addCleanup(self.stop_process, proc)
                for _ in range(60):
                    if args_file.exists(): break
                    time.sleep(.05)
                self.assertTrue(args_file.exists())
                self.assertIn('127.0.0.1:8890:r3n11:8897', args_file.read_text())
                time.sleep(.3)
                self.assertIsNone(proc.poll())
                job_pid=int((self.home/'job-pid').read_text())
                self.stop_process(proc)
                with self.assertRaises(ProcessLookupError): os.kill(job_pid, 0)

    def test_sshd_only_does_not_forward(self):
        self.assertEqual(self.run_cmd('local/t4-start', '1', 'sshd').returncode, 0)
        args=(self.home/'ssh.log').read_text().splitlines()
        self.assertNotIn('-L', args)
        self.assertNotIn('-O', args)
        self.assertFalse((self.home/'browser.log').exists())

    def test_failed_ssh_preserves_private_transport_log(self):
        self.env['T4_SSH_LOGGING'] = 'true'
        self.env.pop('T4_DIAGNOSTICS_DIR', None)
        self.env.pop('XDG_STATE_HOME', None)
        self.mock('ssh', '''printf '%s\\n' "$@" > "$LOG"
while [[ $# -gt 0 ]]; do
    if [[ $1 == -E ]]; then shift; printf 'mock transport failure\\n' > "$1"; fi
    shift
done
exit 255''')
        default = self.home/'.local/state/t4-connection/diagnostics'
        xdg = self.home/'xdg state'
        xdg_diagnostics = xdg/'t4-connection/diagnostics'
        override = self.home/'custom logs'
        config = self.home/'diagnostics-config'
        self.env['T4_CONFIG'] = str(config)
        for directory in (default, xdg_diagnostics, override):
            with self.subTest(directory=directory.name):
                if directory != default:
                    self.env['XDG_STATE_HOME'] = str(xdg)
                if directory == override:
                    config.write_text('T4_DIAGNOSTICS_DIR="$HOME/custom logs"\n')
                result = self.run_cmd('local/t4-start', '1', 'sshd')
                self.assertEqual(result.returncode, 255, result.stderr)
                files = [p for p in directory.glob('ssh.*') if '.network.jsonl' not in p.name]
                self.assertEqual(len(files), 1)
                self.assertTrue(files[0].read_text().startswith('mock transport failure\n'))
                self.assertIn('SSH exit status: 255', files[0].read_text())
                self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
                self.assertIn(str(files[0]), result.stderr)

    def test_diagnostics_directory_is_not_created_when_logging_is_disabled(self):
        directory = self.home/'disabled diagnostics'
        self.env.update(T4_SSH_LOGGING='false', T4_DIAGNOSTICS_DIR=str(directory))
        result = self.run_cmd('local/t4-start', '1', 'sshd')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(directory.exists())
        self.assertNotIn('-E', (self.home/'ssh.log').read_text().splitlines())

    def test_browser_opens_only_after_forward_and_http_with_opt_out(self):
        self.mock('ssh', r'''if [[ " $* " == *" -O forward "* ]]; then
    touch "$HOME/forward-ready"
    exit "${TEST_FORWARD_EXIT:-0}"
fi
echo 'T4_READY code-server r3n11 8897 123'
exec sleep 30''')
        self.mock('curl', r'''test -f "$HOME/forward-ready" || exit 9
echo probe >> "$HOME/http-probes"
printf '%s' "${TEST_HTTP_STATUS:-302}"''')
        for name, options, config, forward, http, opened in [
                ('default', [], 'true', '0', '302', True),
                ('disabled', ['--no-open-browser'], 'true', '0', '302', False),
                ('config_disabled', [], 'false', '0', '302', False),
                ('explicit_enable', ['--open-browser'], 'false', '0', '401', True),
                ('forward_failed', [], 'true', '255', '302', False),
                ('http_failed', [], 'true', '0', '000', False)]:
            with self.subTest(name=name):
                for file in ('browser.log', 'http-probes', 'forward-ready'):
                    (self.home/file).unlink(missing_ok=True)
                self.env.update(T4_OPEN_BROWSER=config, TEST_FORWARD_EXIT=forward,
                                TEST_HTTP_STATUS=http, T4_LOCAL_PORT='9001')
                with tempfile.TemporaryFile(mode='w+') as output:
                    proc = subprocess.Popen([str(ROOT/'local/t4-start'), '1', 'code-server', *options],
                                            env=self.env, stdout=output, stderr=output)
                    self.addCleanup(self.stop_process, proc)
                    for _ in range(100):
                        output.seek(0)
                        text = output.read()
                        if ((self.home/'browser.log').exists() or
                                'auto-open failed' in text or 'Automatic forwarding failed' in text or
                                (config == 'false' and not options or '--no-open-browser' in options)
                                and (self.home/'forward-ready').exists()):
                            break
                        time.sleep(.05)
                    self.assertIsNone(proc.poll())
                    self.stop_process(proc)
                self.assertEqual((self.home/'browser.log').exists(), opened)
                if opened:
                    self.assertEqual((self.home/'browser.log').read_text().splitlines(),
                                     ['http://localhost:9001'])
                    self.assertTrue((self.home/'http-probes').exists())

    def test_browser_dry_run_and_options(self):
        result = self.run_cmd('local/t4-start', '--dry-run', '1', 'both')
        self.assertIn('open http://localhost:8890', result.stdout)
        result = self.run_cmd('local/t4-start', '1', 'both', '--no-open-browser', '--dry-run')
        self.assertEqual(result.returncode, 0)
        self.assertNotIn('After HTTP', result.stdout)
        self.assertFalse((self.home/'browser.log').exists())
        self.assertNotEqual(self.run_cmd('local/t4-start', '--unknown').returncode, 0)

    def test_ssh_config_updates_preserves_settings_and_is_idempotent(self):
        config = self.home/'.ssh/config'
        config.parent.mkdir()
        original = 'Host *\n    ServerAliveInterval 30\nHost tsubame4\n    HostName login.example\n'
        config.write_text(original)
        result = self.run_cmd('local/t4-ssh-config')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(config.read_text().endswith(original))
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.env['TEST_STATE'] = 'r4n2 12349 anotheruser'
        self.assertEqual(self.run_cmd('local/t4-ssh-config').returncode, 0)
        actual = subprocess.run(['/usr/bin/ssh', '-G', '-F', str(config), 't4-compute'],
                                text=True, capture_output=True, check=True).stdout
        for value in ('hostname t4-compute', 'user testuser', 'port 22',
                      'hostkeyalias t4-compute', 't4-proxy" %r', 'serveraliveinterval 30', 'controlmaster false'):
            self.assertIn(value, actual)
        self.assertEqual(config.read_text().count('Host t4-compute'), 1)
        backups = list(config.parent.glob('config.before-t4.*'))
        self.assertEqual(self.run_cmd('local/t4-ssh-config').returncode, 0)
        self.assertEqual(list(config.parent.glob('config.before-t4.*')), backups)

    def test_ssh_config_failures_preserve_existing_file(self):
        config = self.home/'.ssh/config'
        config.parent.mkdir()
        for original in ('Host other t4-compute\n    HostName keep\n',
                         '# BEGIN t4-connection managed host\nHost *\n',
                         '# END t4-connection managed host\n'):
            config.write_text(original)
            self.assertNotEqual(self.run_cmd('local/t4-ssh-config').returncode, 0)
            self.assertEqual(config.read_text(), original)
        config.write_text('Host untouched\n')
        self.env['T4_LOGIN'] = 't4-compute'
        self.assertNotEqual(self.run_cmd('local/t4-ssh-config').returncode, 0)
        self.assertEqual(config.read_text(), 'Host untouched\n')

    def test_start_automatically_updates_ssh_config_and_retains_job_on_failure(self):
        self.mock('ssh', r'''if [[ $1 == -G ]]; then echo 'user testuser'; exit; fi
if [[ "$*" == *'cat .local/state'* ]]; then
    printf '%s\n' 'r3n11 12348 testuser'
    exit
fi
printf '%s\n' "$$" > "$HOME/job-pid"
echo 'T4_READY sshd r3n11 12348 123'
exec sleep 30''')
        config = self.home/'.ssh/config'
        for service in ('sshd', 'both'):
            for conflict in (False, True):
                with self.subTest(service=service, conflict=conflict):
                    config.parent.mkdir(exist_ok=True)
                    config.write_text('Host t4-compute\n' if conflict else '')
                    with tempfile.TemporaryFile(mode='w+') as output:
                        proc = subprocess.Popen([str(ROOT/'local/t4-start'), '1', service],
                                                env=self.env, stdout=output, stderr=output)
                        self.addCleanup(self.stop_process, proc)
                        for _ in range(100):
                            output.seek(0)
                            text = output.read()
                            if 'Registered Host' in text or 'Automatic SSH config update failed' in text:
                                break
                            time.sleep(.05)
                        self.assertIn('Automatic SSH config update failed' if conflict else 'Registered Host', text)
                        self.assertIsNone(proc.poll())
                        if not conflict:
                            self.assertIn('ProxyCommand', config.read_text())
                        job_pid = int((self.home/'job-pid').read_text())
                        self.stop_process(proc)
                        with self.assertRaises(ProcessLookupError): os.kill(job_pid, 0)

    def test_proxy_resolves_new_endpoint_without_config_update(self):
        self.assertEqual(self.run_cmd('local/t4-ssh-config').returncode, 0)
        config = self.home/'.ssh/config'
        initial = config.read_bytes()
        for state, endpoint in [('r3n11 22222 testuser', 'r3n11:22222'),
                                ('r4n11 22225 testuser', 'r4n11:22225')]:
            self.env['TEST_STATE'] = state
            result = self.run_cmd('local/t4-proxy', 'testuser')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, '')
            args = (self.home/'ssh.log').read_text().splitlines()
            self.assertIn('-W', args)
            self.assertIn(endpoint, args)
            self.assertEqual(config.read_bytes(), initial)

    def test_proxy_rejects_invalid_state_and_account_mismatch(self):
        for state in ['login1 22222 testuser', 'r4n11 99999 testuser',
                      'r4n11 22222 otheruser', 'r4n11 22222 testuser extra',
                      'r4n11 22222 testuser\necho bad']:
            self.env['TEST_STATE'] = state
            self.assertNotEqual(self.run_cmd('local/t4-proxy', 'testuser').returncode, 0)
            self.assertFalse((self.home/'ssh.log').exists())
        self.mock('ssh', 'exit 255')
        self.assertNotEqual(self.run_cmd('local/t4-proxy', 'testuser').returncode, 0)

    def test_login_node_rejected(self):
        self.mock('hostname', 'echo login1')
        self.assertNotEqual(self.run_cmd('remote/start-code-server').returncode, 0)

    def test_service_cleanup_and_lock(self):
        self.mock('hostname', 'echo r3n11')
        self.mock('code-server', 'echo "HTTP server listening on http://0.0.0.0:8890/"; exec sleep 30')
        self.env['JOB_ID'] = '123'
        state = self.home/'.local/state/t4-connection/code-server'
        proc = subprocess.Popen([str(ROOT/'remote/start-code-server')], env=self.env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(40):
                if state.exists():
                    break
                time.sleep(.1)
            self.assertTrue(state.exists())
            self.assertNotEqual(self.run_cmd('remote/start-code-server').returncode, 0)
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)
            self.assertFalse(state.exists())
            self.assertFalse(Path(str(state)+'.lock').exists())
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def wait_state(self, proc, service):
        state = self.home/'.local/state/t4-connection'/service
        for _ in range(100):
            if state.exists():
                return state.read_text().split()
            if proc.poll() is not None:
                self.fail('Service exited before publishing its endpoint')
            time.sleep(.05)
        self.fail('Service did not publish its endpoint')

    def test_stale_lock_recovery_requires_verified_scheduler_lists(self):
        table = 'job-ID prior name user state\n-----------------------------\n'
        current = table + '123 0.5 session testuser r\n'
        old = table + '456 0.5 old testuser qw\n'
        scenarios = [
            ('expired', current, '', '0', '0', True),
            ('normal_queue_current', '', current, '0', '0', True),
            ('interactive_alive', current + '456 0.5 old testuser r\n', '', '0', '0', False),
            ('normal_queue_waiting', current, old, '0', '0', False),
            ('iqstat_failure', current, '', '1', '0', False),
            ('qstat_failure', current, '', '0', '1', False),
            ('error_with_zero_exit', current, 'unable to contact qmaster', '0', '0', False),
            ('both_empty', '', '', '0', '0', False),
            ('malformed_table', current, table + 'garbage', '0', '0', False),
        ]
        self.mock('iqstat', 'printf "%s" "$IQ_LIST"; exit "$IQ_EXIT"')
        self.mock('qstat', 'printf "%s" "$Q_LIST"; exit "$Q_EXIT"')
        self.mock('sleep', ':')
        self.env['JOB_ID'] = '123'
        for name, iq, q, iq_exit, q_exit, recover in scenarios:
            with self.subTest(name=name):
                state_dir = self.home/name
                lock = state_dir/'sshd.lock'
                lock.mkdir(parents=True)
                (lock/'owner').write_text('r4n11 456 999\n')
                endpoint = state_dir/'sshd'
                endpoint.write_text('r4n11 22222 testuser\n')
                self.env.update(IQ_LIST=iq, Q_LIST=q, IQ_EXIT=iq_exit, Q_EXIT=q_exit)
                result = subprocess.run(['bash', '-c',
                    'source "$1/lib/common.sh"; state_dir=$2; service=sshd; '
                    'lock=$state_dir/sshd.lock; acquire_service_lock',
                    'test', str(ROOT), str(state_dir)], env=self.env, text=True, capture_output=True)
                self.assertEqual(result.returncode == 0, recover, result.stderr)
                archives = list(state_dir.glob('sshd.stale.*'))
                if recover:
                    self.assertEqual(archives, [])
                    self.assertFalse(endpoint.exists())
                    self.assertEqual(list(lock.iterdir()), [])
                else:
                    self.assertEqual(archives, [])
                    self.assertEqual((lock/'owner').read_text(), 'r4n11 456 999\n')
                    self.assertTrue(endpoint.exists())
                self.assertFalse((lock/'recovery').exists())

    def test_invalid_or_incomplete_lock_owner_is_preserved(self):
        self.env['JOB_ID'] = '123'
        self.mock('sleep', ':')
        lock = self.home/'sshd.lock'
        lock.mkdir()
        for owner in [None, '', 'r4n11 bad 999\n', 'r4n11 456 999\nextra',
                      'r4n11 123 999\n', '$(touch injected) 456 999\n']:
            with self.subTest(owner=owner):
                if owner is not None:
                    (lock/'owner').write_text(owner)
                result = subprocess.run(['bash', '-c',
                    'source "$1/lib/common.sh"; state_dir=$HOME; service=sshd; '
                    'lock=$HOME/sshd.lock; acquire_service_lock', 'test', str(ROOT)],
                    env=self.env, text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(lock.exists())
                self.assertFalse((lock/'recovery').exists())

    def test_unknown_owner_recovery_checks_allocations_in_both_queues(self):
        table = 'job-ID prior name user state\n'
        current = table + '123 0.5 session user r\n'
        self.mock('iqstat', 'printf "%s" "$IQ_LIST"; exit "${IQ_EXIT:-0}"')
        self.mock('qstat', 'printf "%s" "$Q_LIST"; exit "${Q_EXIT:-0}"')
        self.mock('sleep', ':')
        self.env['JOB_ID'] = '123'
        scenarios = [
            ('sole_interactive', current, '', '0', '0', True),
            ('sole_normal', '', current, '0', '0', True),
            ('queued', current, table + '456 0.5 other user Eqw\n789 0.5 held user hqw\n', '0', '0', True),
            ('other_interactive', current + '456 0.5 other user r\n', '', '0', '0', False),
            ('other_normal', current, table + '456 0.5 other user r\n', '0', '0', False),
            ('suspended', current, table + '456 0.5 other user s\n', '0', '0', False),
            ('deleting', current, table + '456 0.5 other user dr\n', '0', '0', False),
            ('transferring', current, table + '456 0.5 other user t\n', '0', '0', False),
            ('unknown_state', current, table + '456 0.5 other user unknown\n', '0', '0', False),
            ('current_absent', '', '', '0', '0', False),
            ('iq_failed', current, '', '1', '0', False),
            ('q_failed', current, '', '0', '1', False),
            ('invalid_output', current, 'connection failed', '0', '0', False),
        ]
        for owner in [None, '', 'broken owner\n']:
            for name, iq, q, iq_exit, q_exit, recover in scenarios:
                with self.subTest(owner=owner, scenario=name):
                    state_dir = self.home / (str(owner is None) + str(len(owner or '')) + name)
                    lock = state_dir/'code-server.lock'
                    lock.mkdir(parents=True)
                    if owner is not None:
                        (lock/'owner').write_text(owner)
                    endpoint = state_dir/'code-server'
                    endpoint.write_text('r4n11 8890 user\n')
                    self.env.update(IQ_LIST=iq, Q_LIST=q, IQ_EXIT=iq_exit, Q_EXIT=q_exit)
                    result = subprocess.run(['bash', '-c',
                        'source "$1/lib/common.sh"; state_dir=$2; service=code-server; '
                        'lock=$state_dir/code-server.lock; acquire_service_lock',
                        'test', str(ROOT), str(state_dir)], env=self.env, text=True, capture_output=True)
                    self.assertEqual(result.returncode == 0, recover, result.stderr)
                    self.assertEqual(endpoint.exists(), not recover)
                    self.assertFalse((lock/'recovery').exists())
                    self.assertEqual(list(state_dir.glob('code-server.stale.*')), [])
                    if recover:
                        self.assertEqual(list(lock.iterdir()), [])
                    elif owner is not None:
                        self.assertEqual((lock/'owner').read_text(), owner)

    def test_owner_appearing_during_recovery_is_preserved(self):
        self.env['JOB_ID'] = '123'
        lock = self.home/'sshd.lock'
        lock.mkdir()
        self.mock('iqstat', 'printf "r3n11 123 999\\n" > "$HOME/sshd.lock/owner"; '
                  'printf "job-ID prior name user state\\n123 0.5 session user r\\n"')
        self.mock('qstat', ':')
        self.mock('sleep', ':')
        result = subprocess.run(['bash', '-c',
            'source "$1/lib/common.sh"; state_dir=$HOME; service=sshd; '
            'lock=$HOME/sshd.lock; acquire_service_lock', 'test', str(ROOT)],
            env=self.env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('owner appeared', result.stderr)
        self.assertEqual((lock/'owner').read_text(), 'r3n11 123 999\n')

    def test_concurrent_recovery_queries_are_serial_and_spaced(self):
        self.mock('date', 'echo 1000')
        self.mock('sleep', 'echo "sleep $*" >> "$HOME/queries"')
        self.mock('iqstat', 'echo iqstat >> "$HOME/queries"')
        self.mock('qstat', 'echo qstat >> "$HOME/queries"')
        result = subprocess.run(['bash', '-c',
            'source "$1/lib/common.sh"; state_dir=$HOME; '
            'recovery_scheduler_snapshot & first=$!; '
            'recovery_scheduler_snapshot & second=$!; '
            'wait "$first"; wait "$second"', 'test', str(ROOT)],
            env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.home/'queries').read_text().splitlines(),
                         ['iqstat', 'qstat', 'sleep 61', 'iqstat', 'qstat'])

    def test_concurrent_recovery_has_one_winner(self):
        self.env['JOB_ID'] = '123'
        lock = self.home/'sshd.lock'
        lock.mkdir()
        (lock/'owner').write_text('r4n11 456 999\n')
        self.mock('iqstat', 'touch "$HOME/query-started"; sleep 0.3; '
                  'printf "job-ID prior name user state\\n123 0.5 session user r\\n"')
        self.mock('qstat', ':')
        self.mock('sleep', 'if [[ $1 == 0.3 ]]; then /bin/sleep "$1"; fi')
        args = ['bash', '-c', 'source "$1/lib/common.sh"; state_dir=$HOME; '
                'service=sshd; lock=$HOME/sshd.lock; acquire_service_lock', 'test', str(ROOT)]
        first = subprocess.Popen(args, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True)
        self.addCleanup(self.stop_process, first)
        for _ in range(100):
            if (self.home/'query-started').exists():
                break
            time.sleep(.01)
        self.assertTrue((self.home/'query-started').exists())
        second = subprocess.run(args, env=self.env, text=True, capture_output=True)
        self.assertNotEqual(second.returncode, 0)
        self.assertIn('recovery busy', second.stderr)
        _, error = first.communicate(timeout=5)
        self.assertEqual(first.returncode, 0, error)
        self.assertEqual(list(self.home.glob('sshd.stale.*')), [])
        self.assertEqual(list(lock.iterdir()), [])

    def stop_process(self, proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    def test_remote_collision_changes_endpoint_but_local_port_stays_fixed(self):
        for service in ('code-server', 'sshd'):
            with self.subTest(service=service):
                occupied = socket.socket()
                occupied.bind(('127.0.0.1', 0))
                occupied.listen()
                self.addCleanup(occupied.close)
                initial = occupied.getsockname()[1]
                self.mock('hostname', 'echo r3n11')
                self.env.update(JOB_ID='123', T4_CODE_PORT=str(initial))
                fake = self.bin/'fake-server'
                fake.write_text('#!'+sys.executable+"\n" + r'''import errno, os, socket, sys, time
args=sys.argv[1:]
service=os.environ['TEST_SERVICE']
port=int(args[args.index('--bind-addr')+1].split(':')[-1]) if service=='code-server' else int(args[args.index('-p')+1])
with open(os.environ['HOME']+'/attempts', 'a') as f: f.write(str(port)+'\n')
s=socket.socket()
try:
    s.bind(('127.0.0.1', port))
except OSError as e:
    message=('EADDRINUSE: address already in use 0.0.0.0:%d' % port if service=='code-server' else 'Bind to port %d on 0.0.0.0 failed: Address already in use' % port)
    print(message if e.errno==errno.EADDRINUSE else str(e), flush=True)
    sys.exit(1)
s.listen()
time.sleep(.3)
print('HTTP server listening on http://0.0.0.0:%d/' % port if service=='code-server' else 'Server listening on 0.0.0.0 port %d.' % port, flush=True)
while True:
    conn, _=s.accept()
    conn.sendall(b'owned by test server')
    conn.close()
''')
                fake.chmod(0o755)
                self.env.update(T4_CODE_SERVER=str(fake), TEST_SERVICE=service)
                if service=='code-server':
                    command=[str(ROOT/'remote/start-code-server')]
                else:
                    command=['bash', '-c', 'source "$1"; compute_node; serve sshd "$2" "$3"',
                             'test', str(ROOT/'lib/common.sh'), str(initial), str(fake)]
                proc=subprocess.Popen(command, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.addCleanup(self.stop_process, proc)
                state=self.wait_state(proc, service)
                chosen=int(state[1])
                self.assertGreater(chosen, initial)
                with socket.create_connection(('127.0.0.1', chosen), timeout=2) as conn:
                    self.assertEqual(conn.recv(100), b'owned by test server')
                self.env['TEST_STATE']=' '.join(state)
                local_command='local/t4-forward' if service=='code-server' else 'local/t4-shell'
                self.assertEqual(self.run_cmd(local_command).returncode, 0)
                args=(self.home/'ssh.log').read_text()
                expected=f'127.0.0.1:8890:r3n11:{chosen}' if service=='code-server' else f'-p\n{chosen}\n'
                self.assertIn(expected, args)
                self.stop_process(proc)
                self.assertFalse((self.home/'.local/state/t4-connection'/service).exists())
                occupied.close()

    def test_collision_retries_are_bounded(self):
        self.mock('hostname', 'echo r3n11')
        self.mock('code-server', 'echo attempt >> "$HOME/attempts"; echo "EADDRINUSE 0.0.0.0:${4##*:}" >&2; exit 1')
        self.env.update(JOB_ID='123', T4_PORT_ATTEMPTS='2')
        result=self.run_cmd('remote/start-code-server')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len((self.home/'attempts').read_text().splitlines()), 2)
        self.assertFalse((self.home/'.local/state/t4-connection/code-server').exists())

    def test_port_upper_bound_and_non_collision_error(self):
        self.mock('hostname', 'echo r3n11')
        self.mock('code-server', 'echo attempt >> "$HOME/attempts"; echo "EADDRINUSE 0.0.0.0:${4##*:}" >&2; exit 1')
        self.env.update(JOB_ID='123', T4_CODE_PORT='65535')
        self.assertNotEqual(self.run_cmd('remote/start-code-server').returncode, 0)
        self.assertEqual(len((self.home/'attempts').read_text().splitlines()), 1)
        (self.home/'attempts').unlink()
        self.mock('code-server', 'echo attempt >> "$HOME/attempts"; echo "EADDRINUSE /tmp/unrelated-ipc.sock" >&2; exit 42')
        self.assertEqual(self.run_cmd('remote/start-code-server').returncode, 42)
        self.assertEqual(len((self.home/'attempts').read_text().splitlines()), 1)

    def test_no_state_without_listening_confirmation(self):
        self.mock('hostname', 'echo r3n11')
        self.mock('code-server', 'exec sleep 30')
        self.env.update(JOB_ID='123', T4_STARTUP_TIMEOUT='1')
        result=self.run_cmd('remote/start-code-server')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('No listening confirmation', result.stderr)
        self.assertFalse((self.home/'.local/state/t4-connection/code-server').exists())
        self.assertFalse((self.home/'.local/state/t4-connection/code-server.lock').exists())

    def test_install_preserves_symlink_target_and_runs_commands(self):
        target = self.home/'.local/bin/t4-shell'
        target.parent.mkdir(parents=True)
        original = self.home/'original'
        original.write_text('keep me')
        target.symlink_to(original)
        result = self.run_cmd('local/install')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(original.read_text(), 'keep me')
        self.assertFalse(target.is_symlink())
        self.assertTrue(list(target.parent.glob('t4-shell.before.*')))
        result = subprocess.run([str(target)], env=self.env, capture_output=True)
        self.assertEqual(result.returncode, 0)

    def test_remote_install_registers_session_and_preserves_existing_target(self):
        target=self.home/'.local/bin/start-session'
        target.parent.mkdir(parents=True)
        original=self.home/'old-start-session'
        original.write_text('preserve this')
        target.symlink_to(original)
        result=self.run_cmd('remote/install')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(original.read_text(), 'preserve this')
        self.assertTrue(list(target.parent.glob('start-session.before.*')))
        for name in ('start-session', 'start-user-sshd', 'start-code-server'):
            self.assertTrue(os.access(target.parent/name, os.X_OK))
        result=subprocess.run([str(target), '--help'], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Usage: start-session', result.stdout)
        backups=list(target.parent.glob('*.before.*'))
        self.assertEqual(self.run_cmd('remote/install').returncode, 0)
        self.assertEqual(list(target.parent.glob('*.before.*')), backups)

    def test_service_early_failure_cleans_state(self):
        self.mock('hostname', 'echo r3n11')
        self.mock('code-server', 'exit 42')
        self.env['JOB_ID'] = '123'
        self.assertEqual(self.run_cmd('remote/start-code-server').returncode, 42)
        self.assertFalse((self.home/'.local/state/t4-connection/code-server.lock').exists())


if __name__ == '__main__':
    unittest.main()
