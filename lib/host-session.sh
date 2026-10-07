#!/usr/bin/env bash
# Internal entrypoint on the launch host; installed along with local/t4-start.
set -eo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
state=$HOME/.local/state/t4-connection/launcher
socket=t4-connection-launcher
session=t4-start
umask 077
case ${1:-} in
    start)
        [[ ( $# == 3 || ( $# == 4 && $4 == --force ) ) && $2 =~ ^([1-9]|1[0-9]|2[0-4])$ ]] || exit 2
        case $3 in sshd|code-server|both) ;; *) exit 2 ;; esac
        command -v tmux >/dev/null
        if [[ ${4:-} == --force ]]; then
            bash "$root/lib/stop-interactive.sh" >&2
            # Only replace our launcher after scheduler-confirmed termination.
            if tmux -L "$socket" has-session -t "$session" 2>/dev/null; then
                tmux -L "$socket" kill-session -t "$session"
            fi
        fi
        mkdir -p "$state"
        run=$(mktemp -d "$state/run.XXXXXXXX")
        : > "$run/log"
        printf -v command 'bash %q run %q %q %q' "$root/lib/host-session.sh" "${run##*/}" "$2" "$3"
        if ! tmux -L "$socket" -f /dev/null new-session -d -s "$session" "$command"; then
            rm -f "$run/log"; rmdir "$run"
            exit 1
        fi
        printf '%s\n' "${run##*/}" > "$state/latest"
        printf '%s\n' "${run##*/}"
        ;;
    run)
        [[ $# == 4 && $2 =~ ^run\.[a-zA-Z0-9]+$ ]] || exit 2
        run=$state/$2
        tmux set-option -w remain-on-exit off
        result=0
        "$root/local/t4-start" --no-open-browser "$3" "$4" 2>&1 | tee "$run/log" || result=$?
        printf '%s\n' "$result" > "$run/exit"
        exit "$result"
        ;;
    poll)
        [[ $# == 2 && $2 =~ ^run\.[a-zA-Z0-9]+$ ]] || exit 2
        run=$state/$2
        cat "$run/log"
        if [[ -f $run/exit ]] || ! tmux -L "$socket" has-session -t "$session" 2>/dev/null; then
            printf '\nLaunch session exited.\n' >&2
            exit 1
        fi
        ;;
    log)
        run=$(cat "$state/latest")
        [[ $run =~ ^run\.[a-zA-Z0-9]+$ ]] || exit 2
        tail -n 80 "$state/$run/log"
        ;;
    status) exec tmux -L "$socket" list-sessions ;;
    attach) exec tmux -L "$socket" attach-session -t "$session" ;;
    *) exit 2 ;;
esac
