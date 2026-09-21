#!/usr/bin/env bash
# Sourced by local/t4-start after validation; messages stay in English.
stamp() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*"; }
host_command='bash "$HOME/.local/share/t4-connection/lib/host-session.sh"'
observer=(-o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=2)
if [[ $action != start ]]; then
    tty_args=()
    [[ $action != attach ]] || tty_args=(-t)
    if "$dry"; then printf '%q ' ssh "${tty_args[@]}" "$via" "$host_command $action"; printf '\n'; return; fi
    exec ssh "${tty_args[@]}" "${observer[@]}" "$via" "$host_command $action"
fi
[[ $service == sshd ]] || port "$T4_LOCAL_PORT"
if "$dry"; then
    printf '%q ' ssh "$via" "$host_command start $hours $service"; printf '\n'
    if "$forward" && [[ $service != sshd ]]; then
        printf 'After service readiness, forward localhost:%s on this PC and verify HTTP.\n' "$T4_LOCAL_PORT"
        if "$open_browser"; then printf 'After HTTP is ready, open http://localhost:%s in the browser.\n' "$T4_LOCAL_PORT"; fi
    fi
    return
fi
started=$SECONDS
run=$(ssh "${observer[@]}" "$via" "$host_command start $hours $service") || fail 'Launch failed. Inspect the launch host with --status or --log; do not blindly retry.'
[[ $run =~ ^run\.[a-zA-Z0-9]+$ ]] || fail 'Invalid launch identifier. Check --status before retrying.'
stamp "Launch requested on $via ($hours hours, $service)."
printf 'Inspect: t4-start --via %s --status | --log | --attach\n' "$via"
if ! "$forward"; then return; fi
stamp 'Waiting for service readiness. Ctrl-C leaves the remote job running.'
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
while :; do
    if ! output=$(ssh "${observer[@]}" "$via" "$host_command poll $run"); then
        printf '%s\n' "$output" >&2
        fail 'Launch session exited or is unreachable. No stop was sent; use --status or --log.'
    fi
    code_ready=$(printf '%s\n' "$output" | tr -d '\r' | grep -E '^T4_READY code-server r[0-9]+n[0-9]+ [0-9]{4,5} [0-9]+$' | tail -n 1 || :)
    ssh_ready=$(printf '%s\n' "$output" | tr -d '\r' | grep -E '^T4_READY sshd r[0-9]+n[0-9]+ [0-9]{4,5} [0-9]+$' | tail -n 1 || :)
    case $service in
        both) [[ -n $code_ready && -n $ssh_ready ]] && break ;;
        code-server) [[ -n $code_ready ]] && break ;;
        sshd) [[ -n $ssh_ready ]] && break ;;
    esac
    sleep 3
done
if [[ $service != code-server ]]; then
    "$(dirname "$0")/t4-ssh-config" || printf 'SSH config update failed; the remote job continues.\n' >&2
fi
ready=${code_ready:-$ssh_ready}
read -r _ ready_service node remote_port job_id <<< "$ready"
port "$remote_port"
stamp "$ready_service ready: $node:$remote_port / Job $job_id (elapsed: $((SECONDS-started))s)."
if [[ $service == sshd ]]; then return; fi
# Forward to this launch's endpoint, rather than rereading a possibly changed state.
umask 077
session_dir=$(mktemp -d "${TMPDIR:-/tmp}/t4-via.XXXXXXXX")
forward_pid=
cleanup_via() {
    trap - EXIT INT TERM HUP
    if [[ -n $forward_pid ]]; then kill "$forward_pid" 2>/dev/null || :; wait "$forward_pid" 2>/dev/null || :; fi
    rm -f "$session_dir/control"
    rmdir "$session_dir"
}
trap cleanup_via EXIT
trap 'stamp "Stopping local forwarding; the remote job continues."; exit 130' INT
stamp 'Starting local forwarding and checking HTTP...'
ssh -S "$session_dir/control" -o ControlMaster=yes -o ControlPersist=no \
    -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
    -N -T -L "127.0.0.1:$T4_LOCAL_PORT:$node:$remote_port" "$T4_LOGIN" &
forward_pid=$!
http_ready=false
for ((attempt=0; attempt<30; attempt++)); do
    if ! kill -0 "$forward_pid" 2>/dev/null; then
        result=0; wait "$forward_pid" || result=$?; forward_pid=
        printf 'Local forwarding failed; the remote job continues.\n' >&2
        (( result != 0 )) || result=1
        exit "$result"
    fi
    # Verify our own SSH master before accepting HTTP from the local port.
    if ssh -S "$session_dir/control" -O check "$T4_LOGIN" >/dev/null 2>&1; then
        status=$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:$T4_LOCAL_PORT/" || :)
        case $status in 2??|3??|401|403) http_ready=true; break ;; esac
    fi
    sleep 1
done
if "$http_ready"; then
    stamp "READY (elapsed: $((SECONDS-started))s)"
    printf '  -> http://localhost:%s\n  Ctrl-C stops local forwarding only; the remote job continues.\n' "$T4_LOCAL_PORT"
    if "$open_browser"; then
        if [[ $(uname -s) == Darwin ]]; then opener=(open)
        elif command -v xdg-open >/dev/null 2>&1; then opener=(xdg-open)
        else opener=(false); fi
        "${opener[@]}" "http://localhost:$T4_LOCAL_PORT" || printf 'Browser auto-open failed; open the URL manually.\n' >&2
    fi
else
    stamp 'HTTP readiness is not yet confirmed. Forwarding remains active.'
fi
result=0
wait "$forward_pid" || result=$?
forward_pid=
exit "$result"
