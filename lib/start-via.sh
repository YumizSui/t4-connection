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
force_arg=
if "$force"; then force_arg=" --force"; fi
[[ $service == sshd ]] || port "$T4_LOCAL_PORT"
if "$dry"; then
    printf '%q ' ssh "$via" "$host_command start $hours $service$force_arg"; printf '\n'
    if "$forward" && [[ $service != sshd ]]; then
        printf 'After service readiness, forward localhost:%s on this PC and verify HTTP.\n' "$T4_LOCAL_PORT"
        if "$open_browser"; then printf 'After HTTP is ready, open http://localhost:%s in the browser.\n' "$T4_LOCAL_PORT"; fi
    fi
    return
fi
started=$SECONDS
run=$(ssh "${observer[@]}" "$via" "$host_command start $hours $service$force_arg") || fail 'Launch failed. Inspect the launch host with --status or --log; do not blindly retry.'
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
source "$(dirname "$0")/../lib/forward-ready.sh"
