import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SchedulerReuse(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        self.env = dict(os.environ, HOME=str(self.home),
                        T4_CONFIG=str(self.home / 'absent'),
                        PATH=f'{self.bin}:/usr/bin:/bin')
        self.mock('sleep', ':')
        for name in ('iqstat', 'qstat'):
            self.mock(name, f'''echo {name} >> "$HOME/events"
if [[ ${{BAD:-}} == {name} ]]; then echo error; exit 1; fi
if [[ ${{BAD:-}} == malformed ]]; then echo error; exit 0; fi
echo 'job-ID prior name user state submit/start at queue slots'
cat "$HOME/{name}.rows"''')
            (self.home / f'{name}.rows').write_text('')
        self.mock('ssh', '''echo "$*" >> "$HOME/ssh.log"
if [[ $* == *'bash -s -- '* ]]; then
  echo "${REUSE_RESPONSE:-T4_READY code-server r4n11 6606 106731}"
  exit "${REUSE_EXIT:-0}"
fi
echo T4_WSL_REUSED''')
        self.mock('t4-forward', 'echo "$*" > "$HOME/forward"; exit 9')

    def mock(self, name, body):
        p = self.bin / name
        p.write_text('#!/bin/bash\n' + body + '\n')
        p.chmod(0o755)

    def run_script(self, script, *args):
        return subprocess.run(['bash', str(ROOT / script), *args], env=self.env,
                              capture_output=True, text=True, timeout=10)

    def allocation(self, queue='iqstat', state='r', node='r4n11', name='QRLOGIN'):
        (self.home / f'{queue}.rows').write_text(
            f'106731 0.5 {name} {os.environ.get("USER", "user")} {state} 10/02/2026 09:18:10 interactive@{node} 2\n')

    def test_unrelated_batch_jobs_permit_launch_with_stale_endpoint(self):
        self.endpoint(job='107486')
        for state in ('r', 'qw', 'Eqw'):
            self.allocation(queue='qstat', state=state, name='phd_weight')
            r = self.run_script('lib/check-reusable-service.sh')
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertEqual(r.stdout, '')

    def test_normal_queue_interactive_jobs_block_launch_without_endpoint(self):
        for name in ('QRLOGIN', 'QLOGIN', 'QSH'):
            for state in ('r', 'qw'):
                self.allocation(queue='qstat', state=state, name=name)
                r = self.run_script('lib/check-reusable-service.sh')
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout.strip(), 'T4_ALLOCATION_EXISTS')

    def test_dedicated_queue_jobs_block_regardless_of_name(self):
        self.allocation(name='env')
        r = self.run_script('lib/check-reusable-service.sh')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), 'T4_ALLOCATION_EXISTS')

    def test_terminating_interactive_jobs_report_job_state_and_node(self):
        for queue in ('iqstat', 'qstat'):
            for status in ('dr', 'dRr', 'dt'):
                for other in ('iqstat', 'qstat'):
                    (self.home / f'{other}.rows').write_text('')
                self.allocation(queue=queue, state=status)
                r = self.run_script('lib/check-reusable-service.sh')
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout.strip(), 'T4_ALLOCATION_TERMINATING')
                self.assertIn(f'job 106731 (state {status}, node r4n11)', r.stderr)

    def test_terminating_service_owner_is_not_reused(self):
        self.endpoint()
        self.allocation(state='dr', name='env')
        r = self.run_script('lib/check-reusable-service.sh')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), 'T4_ALLOCATION_TERMINATING')
        self.assertNotIn('T4_READY', r.stdout)

    def test_matching_batch_service_is_reused(self):
        self.allocation(queue='qstat', name='server')
        self.endpoint()
        r = self.run_script('lib/check-reusable-service.sh')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('T4_READY code-server r4n11 6606 106731', r.stdout)

    def endpoint(self, node='r4n11', job='106731'):
        state = self.home / '.local/state/t4-connection'
        (state / 'code-server.lock').mkdir(parents=True)
        (state / 'code-server').write_text(f'{node} 6606 {subprocess.check_output(["id", "-un"], text=True).strip()}\n')
        (state / 'code-server.lock/owner').write_text(f'{node} {job} 1234\n')

    def test_empty_both_queues_permits_launch(self):
        self.assertEqual(self.run_script('lib/check-reusable-service.sh').returncode, 3)

    def test_matching_interactive_and_normal_queue_services(self):
        self.endpoint()
        for queue in ('iqstat', 'qstat'):
            (self.home / 'iqstat.rows').write_text('')
            self.allocation(queue)
            r = self.run_script('lib/check-reusable-service.sh')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('T4_READY code-server r4n11 6606 106731', r.stdout)

    def test_pending_and_missing_endpoint_never_permit_launch(self):
        for state in ('r', 'qw'):
            self.allocation(state=state)
            r = self.run_script('lib/check-reusable-service.sh')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), 'T4_ALLOCATION_EXISTS')

    def test_mismatched_owner_never_permits_launch(self):
        self.allocation()
        self.endpoint(job='999')
        r = self.run_script('lib/check-reusable-service.sh')
        self.assertEqual(r.stdout.strip(), 'T4_ALLOCATION_EXISTS')
        self.assertEqual(r.returncode, 0)

    def test_failed_and_malformed_queries_abort(self):
        for bad in ('iqstat', 'qstat', 'malformed'):
            self.env['BAD'] = bad
            self.assertEqual(self.run_script('lib/check-reusable-service.sh').returncode, 1)

    def test_both_requires_services_from_same_allocation(self):
        self.allocation()
        self.endpoint()
        r = self.run_script('lib/check-reusable-service.sh', 'both')
        self.assertEqual(r.stdout.strip(), 'T4_ALLOCATION_EXISTS')
        state = self.home / '.local/state/t4-connection'
        (state / 'sshd.lock').mkdir()
        user = subprocess.check_output(['id', '-un'], text=True).strip()
        (state / 'sshd').write_text(f'r4n11 22222 {user}\n')
        (state / 'sshd.lock/owner').write_text('r4n11 106731 4321\n')
        r = self.run_script('lib/check-reusable-service.sh', 'both')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(r.stdout.splitlines()), 2)
        self.assertIn('T4_READY sshd r4n11 22222 106731', r.stdout)
        (state / 'sshd.lock/owner').write_text('r4n11 999 4321\n')
        r = self.run_script('lib/check-reusable-service.sh', 'both')
        self.assertEqual(r.stdout.strip(), 'T4_ALLOCATION_EXISTS')

    def test_partial_batch_service_blocks_duplicate_launch(self):
        self.allocation(queue='qstat', name='server')
        self.endpoint()
        r = self.run_script('lib/check-reusable-service.sh', 'both')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), 'T4_ALLOCATION_EXISTS')


if __name__ == '__main__':
    unittest.main()
