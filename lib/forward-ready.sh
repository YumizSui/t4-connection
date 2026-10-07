# Sourced by t4-start after a new launch or scheduler-confirmed reuse.
if [[ $service != code-server ]]; then
    "$(dirname "$0")/t4-ssh-config" || printf 'SSH config update failed; the remote job continues.\n' >&2
fi
ready=${code_ready:-$ssh_ready}
read -r _ ready_service node remote_port job_id <<< "$ready"
port "$remote_port"
stamp "$ready_service ready: $node:$remote_port / Job $job_id (elapsed: $((SECONDS-started))s)."
if [[ $service == sshd ]] || ! "$forward"; then return; fi
# Forward to the verified endpoint, without rereading a possibly changed state.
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
