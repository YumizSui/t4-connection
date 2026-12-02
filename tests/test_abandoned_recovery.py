"""Regression coverage for recoveries interrupted by job termination."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TABLE = 'job-ID prior name user state\n'
CURRENT = TABLE + '123 0.5 session user r\n'


class AbandonedRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        bindir = self.home / 'bin'
        bindir.mkdir()
        for name, body in {
            'flock': f'''exec "{sys.executable}" -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX)' ''',
            'iqstat': 'echo iqstat >> "$HOME/queries"; printf "%s" "$IQ_LIST"; exit "${IQ_EXIT:-0}"',
            'qstat': 'echo qstat >> "$HOME/queries"; printf "%s" "$Q_LIST"; exit "${Q_EXIT:-0}"',
            'sleep': ':',
        }.items():
            script = bindir / name
            script.write_text('#!/bin/bash\n' + body + '\n')
            script.chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.home), T4_CONFIG=str(self.home/'absent'),
                        PATH=f'{bindir}:/usr/bin:/bin', JOB_ID='123',
                        IQ_LIST=CURRENT, Q_LIST='')
        self.lock = self.home / 'sshd.lock'
        self.lock.mkdir()
        (self.lock/'owner').write_text('r3n11 456 999\n')
        self.recovery = self.lock / 'recovery'
        self.recovery.mkdir()
        self.endpoint = self.home/'sshd'
        self.endpoint.write_text('r3n11 22222 user\n')

    def run_recovery(self):
        return subprocess.run(['bash', '-c',
            'source "$1/lib/common.sh"; state_dir=$HOME; service=sshd; '
            'lock=$HOME/sshd.lock; acquire_service_lock', 'test', str(ROOT)],
            env=self.env, capture_output=True, text=True)

    def assert_retained(self):
        result = self.run_recovery()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.recovery.exists())
        self.assertTrue(self.endpoint.exists())
        self.assertEqual((self.lock/'owner').read_text(), 'r3n11 456 999\n')

    def age_legacy(self):
        old = time.time() - 180
        os.utime(self.recovery, (old, old))

    def test_old_empty_legacy_recovery_is_reclaimed(self):
        self.age_legacy()
        result = self.run_recovery()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.lock.iterdir()), [])
        self.assertFalse(self.endpoint.exists())

    def test_finished_recovery_owner_is_reclaimed(self):
        (self.recovery/'job-789').mkdir()
        result = self.run_recovery()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.lock.iterdir()), [])
        self.assertEqual((self.home/'queries').read_text().splitlines(), ['iqstat', 'qstat'])

    def test_concurrent_recovery_queries_are_serial_and_spaced(self):
        for name, body in {
            'date': 'echo 1000',
            'sleep': 'echo "sleep $*" >> "$HOME/queries"',
        }.items():
            script = self.home/'bin'/name
            script.write_text('#!/bin/bash\n' + body + '\n')
            script.chmod(0o755)
        result = subprocess.run(['bash', '-c',
            'source "$1/lib/common.sh"; state_dir=$HOME; '
            'recovery_scheduler_snapshot & first=$!; '
            'recovery_scheduler_snapshot & second=$!; '
            'wait "$first"; wait "$second"', 'test', str(ROOT)],
            env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.home/'queries').read_text().splitlines(),
                         ['iqstat', 'qstat', 'sleep 61', 'iqstat', 'qstat'])

    def test_fresh_ownerless_recovery_is_retained(self):
        self.assert_retained()

    def test_finished_recovery_with_unrelated_allocation_is_reclaimed(self):
        (self.recovery/'job-789').mkdir()
        self.env['Q_LIST'] = TABLE + '999 0.5 batch user r\n'
        result = self.run_recovery()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.lock.iterdir()), [])

    def test_live_recovery_in_normal_queue_is_retained(self):
        (self.recovery/'job-789').mkdir()
        self.env['Q_LIST'] = TABLE + '789 0.5 recovery user r\n'
        self.assert_retained()

    def test_same_job_recovery_is_retained(self):
        (self.recovery/'job-123').mkdir()
        self.assert_retained()

    def test_unknown_legacy_recovery_with_other_allocation_is_retained(self):
        self.age_legacy()
        self.env['Q_LIST'] = TABLE + '789 0.5 other user s\n'
        self.assert_retained()

    def test_scheduler_failure_retains_recovery(self):
        self.age_legacy()
        self.env['Q_EXIT'] = '1'
        self.assert_retained()

    def test_malformed_scheduler_output_retains_recovery(self):
        self.age_legacy()
        self.env['Q_LIST'] = 'connection failed'
        self.assert_retained()

    def test_current_job_must_be_visible(self):
        self.age_legacy()
        self.env['IQ_LIST'] = ''
        self.assert_retained()

    def test_live_service_owner_still_blocks_reclamation(self):
        self.age_legacy()
        self.env['IQ_LIST'] += '456 0.5 service user r\n'
        self.assert_retained()

    def test_nonempty_unrecognized_recovery_is_retained(self):
        (self.recovery/'unexpected').write_text('preserve')
        self.age_legacy()
        self.assert_retained()
