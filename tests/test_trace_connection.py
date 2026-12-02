import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location('trace_connection', Path(__file__).resolve().parents[1]/'lib/trace-connection.py')
trace = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trace)


class TraceConnection(unittest.TestCase):
    def test_tcp_only_records_sockets_owned_by_the_target_pid(self):
        other = 'ESTAB 0 0 192.0.2.2:40001 192.0.2.1:22 users:(("ssh",pid=1234,fd=3)) retrans:0/99'
        target = 'ESTAB 0 0 192.0.2.2:40002 192.0.2.1:22 users:(("ssh",pid=123,fd=3)) retrans:0/2'
        no_owner = 'TIME-WAIT 0 0 192.0.2.2:40003 192.0.2.1:22'
        tunnel = 'ESTAB 0 0 127.0.0.1:8890 127.0.0.1:40004 users:(("ssh",pid=123,fd=6))'
        stdout = '\n'.join([other] * 200 + [target, no_owner, tunnel])
        result = subprocess.CompletedProcess(['ss'], 0, stdout, 'unrelated notice')
        with patch.object(trace.subprocess, 'run', return_value=result) as run:
            self.assertEqual(trace.tcp_snapshot(123), {'exit': 0, 'output': target+'\n'+tunnel})
            run.assert_called_once_with(['ss', '-H', '-O', '-tinop'], capture_output=True, text=True, timeout=3)

    def test_tcp_does_not_infer_ownership_without_process_information(self):
        result = subprocess.CompletedProcess(['ss'], 0, 'ESTAB 0 0 192.0.2.2:40001 192.0.2.1:22', '')
        with patch.object(trace.subprocess, 'run', return_value=result):
            self.assertEqual(trace.tcp_snapshot(123), {'exit': 0, 'output': ''})

    def test_missing_pid_does_not_probe_network(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory)/'trace.jsonl'
            with patch.object(trace, 'identity', return_value=None), patch.object(trace, 'command') as cmd:
                self.assertEqual(trace.main(['--pid', '123', '--log', str(log)]), 0)
                cmd.assert_not_called()
            self.assertEqual(json.loads(log.read_text())['reason'], 'target_not_running')
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_reused_pid_stops_without_probing_or_signalling_target(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory)/'trace.jsonl'
            with patch.object(trace, 'identity', side_effect=['original-start', 'new-start']), \
                 patch.object(trace, 'command', return_value={'exit': 0, 'output': 'hostname example.test'}), \
                 patch.object(trace, 'resolve', return_value='192.0.2.1'), \
                 patch.object(trace, 'sample') as sample, patch.object(trace.os, 'kill') as kill:
                self.assertEqual(trace.main(['--pid', '123', '--log', str(log)]), 0)
                sample.assert_not_called()
                kill.assert_not_called()
            self.assertEqual(json.loads(log.read_text().splitlines()[-1])['reason'], 'target_exited_or_pid_reused')

    def test_pid_reuse_during_sample_discards_the_sample(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory)/'trace.jsonl'
            with patch.object(trace, 'identity', side_effect=['original', 'original', 'reused']), \
                 patch.object(trace, 'command', return_value={'exit': 0, 'output': 'hostname example.test'}), \
                 patch.object(trace, 'resolve', return_value='192.0.2.1'), \
                 patch.object(trace, 'sample', return_value={'pid': 123}) as sample, \
                 patch.object(trace, 'windows_probes') as windows:
                self.assertEqual(trace.main(['--pid', '123', '--log', str(log)]), 0)
                sample.assert_called_once_with(123, ['192.0.2.1'])
                windows.assert_not_called()
            events = [json.loads(line)['event'] for line in log.read_text().splitlines()]
            self.assertEqual(events, ['start', 'end'])
