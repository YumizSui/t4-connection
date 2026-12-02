#!/usr/bin/env python3
"""Bounded, metadata-only diagnostics for one Linux SSH process."""
import argparse
import base64
import concurrent.futures
import datetime
import json
import logging
import logging.handlers
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import threading
import time


def command(args, timeout=5, *, output_filter=None):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        if output_filter is None:
            output = p.stdout + p.stderr
        else:
            output = output_filter(p.stdout) if p.returncode == 0 else p.stderr
        return {"exit": p.returncode, "output": output.strip()[:16000]}
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"exit": -1, "output": type(e).__name__}


def identity(pid):
    try:
        path = Path('/proc') / str(pid) / 'stat'
        if path.stat().st_uid != os.getuid():
            return None
        fields = path.read_text().rsplit(') ', 1)[1].split()
        return None if fields[0] == 'Z' else fields[19]
    except (OSError, IndexError):
        return None


def resolve(host):
    return socket.getaddrinfo(host, 22, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]


def windows_probes(peers):
    powershell = Path('/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
    if not powershell.exists():
        return {"available": False}
    hosts = ','.join("'" + ip + "'" for ip in peers)
    script = r'''[Console]::OutputEncoding=[Text.Encoding]::UTF8
$ProgressPreference='SilentlyContinue'
$result=foreach($ip in @(__HOSTS__)) {
  $tcp=New-Object Net.Sockets.TcpClient
  $clock=[Diagnostics.Stopwatch]::StartNew()
  $ok=$false
  try { $a=$tcp.BeginConnect($ip,22,$null,$null)
    if($a.AsyncWaitHandle.WaitOne(2000)) { $tcp.EndConnect($a); $ok=$true }
  } catch {} finally { $tcp.Close() }
  [pscustomobject]@{ip=$ip;tcp22=$ok;elapsed_ms=$clock.ElapsedMilliseconds}
}
ConvertTo-Json -InputObject @($result) -Compress'''.replace('__HOSTS__', hosts)
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    return command([str(powershell), '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded], 8)


def tcp_snapshot(pid):
    owner = re.compile(r'\bpid=' + str(pid) + r',fd=\d+\)')

    def owned_sockets(output):
        return '\n'.join(line for line in output.splitlines() if owner.search(line))

    # One row per TCP socket. Filter before bounding the output, and do not
    # infer ownership from the destination (other sessions may share it).
    return command(['ss', '-H', '-O', '-tinop'], 3, output_filter=owned_sockets)


def sample(pid, peers):
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        ping = dict(zip(peers, executor.map(
            lambda ip: command(['ping', '-n', '-c', '1', '-W', '2', ip], 3), peers)))
    return {"pid": pid, "ping": ping, "tcp": tcp_snapshot(pid)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--ssh-host', default='tsubame4')
    parser.add_argument('--log', type=Path, required=True)
    parser.add_argument('--interval', type=float, default=15)
    args = parser.parse_args(argv)
    if args.pid <= 1 or args.interval < 1:
        parser.error('pid must be >1 and interval must be >=1')
    os.umask(0o077)
    args.log.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(args.log, maxBytes=2*1024*1024, backupCount=2)
    logger = logging.getLogger('t4-connection-trace')
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stopped.set())

    def emit(event, **data):
        logger.info(json.dumps(dict(event=event, time=datetime.datetime.now().astimezone().isoformat(),
                                    monotonic=time.monotonic(), **data), ensure_ascii=False))

    start = identity(args.pid)
    if start is None:
        emit('end', reason='target_not_running', pid=args.pid)
        handler.close()
        logger.removeHandler(handler)
        return 0
    settings = command(['ssh', '-G', args.ssh_host])
    allowed = {'hostname', 'serveraliveinterval', 'serveralivecountmax', 'ipqos', 'tcpkeepalive'}
    config = dict(line.split(None, 1) for line in settings['output'].splitlines()
                  if len(line.split(None, 1)) == 2 and line.split(None, 1)[0] in allowed)
    try:
        peers = list(dict.fromkeys([resolve(config.get('hostname', args.ssh_host)),
                                   resolve('login1.t4.gsic.titech.ac.jp')]))
    except OSError as error:
        emit('end', reason='dns_error', error=str(error))
        handler.close()
        logger.removeHandler(handler)
        return 1
    emit('start', pid=args.pid, peers=peers, configured_ssh=config,
         note='Configuration applies to new connections; this PID may use earlier values.',
         route=command(['ip', 'route', 'get', peers[0]]))
    last_windows = 0
    previous_retrans = 0
    while not stopped.is_set() and identity(args.pid) == start:
        snapshot = sample(args.pid, peers)
        if identity(args.pid) != start:
            break
        emit('sample', **snapshot)
        retrans = sum(int(n) for n in re.findall(r'retrans:\d+/(\d+)', snapshot['tcp']['output']))
        receive_ages = re.findall(r'lastrcv:(\d+)', snapshot['tcp']['output'])
        stalled = bool(receive_ages) and max(map(int, receive_ages)) >= 120000
        unhealthy = snapshot['ping'][peers[0]]['exit'] != 0 or retrans > previous_retrans or stalled
        now = time.monotonic()
        if not stopped.is_set() and (last_windows == 0 or unhealthy and now-last_windows >= 120):
            emit('windows_tcp', probes=windows_probes(peers))
            last_windows = now
        previous_retrans = retrans
        stopped.wait(args.interval)
    emit('end', reason='trace_stopped' if stopped.is_set() else 'target_exited_or_pid_reused', pid=args.pid)
    handler.close()
    logger.removeHandler(handler)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
