#!/usr/bin/env bash
# Run on the login node via `bash -s`; no remote installation is needed.
# Return 3 only when scheduler evidence permits a fresh launch.
set -eo pipefail
fail() { printf 'Cannot decide whether to reuse: %s. No new job was started.\n' "$*" >&2; exit 1; }
service=${1:-code-server}
[[ $service == code-server || $service == sshd || $service == both ]] || fail 'invalid service'
listing() {
    local data
    data=$(LC_ALL=C "$1" -u "$(id -un)" 2>&1) || return 1
    printf '%s\n' "$data" | awk '
        NF == 0 { next }
        $1 == "job-ID" { header=1; next }
        /^[-[:space:]]+$/ { next }
        header && $1 ~ /^[0-9]+$/ && NF >= 5 {
            node="-"
            for (i=6; i<=NF; i++) if ($i ~ /@/) {
                split($i, parts, "@"); split(parts[2], host, "."); node=host[1]
            }
            print $1, $5, node, $3; next
        }
        { bad=1 }
        END { if (bad) exit 1 }
    '
}
iq=$(listing iqstat) || fail 'iqstat failed or returned unexpected output'
q=$(listing qstat) || fail 'qstat failed or returned unexpected output'
jobs=$(printf '%s\n%s\n' "$iq" "$q")
state=$HOME/.local/state/t4-connection
# Keep all jobs for endpoint matching, including services launched in batch jobs.
if [[ -z $(printf '%s\n' "$jobs" | awk 'NF {print $1}') ]]; then exit 3; fi
services=($service)
[[ $service != both ]] || services=(code-server sshd)
ready=
matched=false
complete=true
first_node=
first_job=
for service in "${services[@]}"; do
    found=false
    if [[ -f $state/$service && -f $state/$service.lock/owner ]]; then
        endpoint=$(cat "$state/$service") || fail 'missing service endpoint'
        owner=$(cat "$state/$service.lock/owner") || fail 'missing service owner'
        read -r node remote_port remote_user extra <<< "$endpoint"
        [[ $endpoint != *$'\n'* && $node =~ ^r[0-9]+n[0-9]+$ && $remote_port =~ ^[0-9]{4,5}$ && $remote_user == "$(id -un)" && -z $extra ]] || fail 'invalid service endpoint'
        (( 10#$remote_port >= 1024 && 10#$remote_port <= 65535 )) || fail 'invalid service port'
        read -r owner_node job pid extra <<< "$owner"
        [[ $owner != *$'\n'* && $owner_node == "$node" && $job =~ ^[0-9]+$ && $pid =~ ^[0-9]+$ && -z $extra ]] || fail 'invalid service owner'
        if printf '%s\n' "$jobs" | awk -v job="$job" -v node="$node" '$1 == job && $2 == "r" && $3 == node { found=1 } END { exit !found }'; then
            found=true
            matched=true
            if [[ -n $first_job && ( $job != "$first_job" || $node != "$first_node" ) ]]; then complete=false; fi
            first_job=$job
            first_node=$node
            ready+="T4_READY $service $node $remote_port $job"$'\n'
        fi
    fi
    "$found" || complete=false
done
if "$complete"; then
    printf '%s' "$ready"
    exit 0
fi
# Only connection allocations veto a fresh launch. Unrelated batch work does
# not provide an interactive session. Keep pending interactive jobs as well.
interactive=$(printf '%s\n' "$q" | awk '$4 == "QRLOGIN" || $4 == "QLOGIN" || $4 == "QSH"')
if ! "$matched" && [[ -z $(printf '%s\n%s\n' "$iq" "$interactive" | awk 'NF {print $1}') ]]; then exit 3; fi
terminating=$(printf '%s\n%s\n' "$iq" "$interactive" | awk '$2 ~ /d/')
if [[ -n $terminating ]]; then
    while read -r job status node _; do
        printf 'Connection allocation is terminating: job %s (state %s, node %s).\n' "$job" "$status" "$node" >&2
    done <<< "$terminating"
    printf 'T4_ALLOCATION_TERMINATING\n'
    exit 0
fi
printf 'T4_ALLOCATION_EXISTS\n'
