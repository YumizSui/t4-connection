# Sourced by t4-start for both direct and --via launches.
stamp() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*"; }
started=$SECONDS
[[ $service == sshd ]] || port "$T4_LOCAL_PORT"
result=0
reuse=$(ssh -o ConnectTimeout=10 "$T4_LOGIN" "bash -s -- $service" < "$(dirname "$0")/../lib/check-reusable-service.sh") || result=$?
case $result in
    3) return ;;
    0) ;;
    *) fail 'Scheduler reuse check failed; no new job was started.' ;;
esac
if [[ $reuse == T4_ALLOCATION_TERMINATING ]]; then
    stamp 'An existing allocation is terminating; no new job was started.'
    fail 'Wait until the job disappears from iqstat/qstat before restarting. If deletion remains stuck, contact TSUBAME support with the job ID and node.'
fi
if [[ $reuse == T4_ALLOCATION_EXISTS ]]; then
    stamp 'An existing allocation has no matching service ready; no new job was started.'
    if ! "$forward"; then exit 0; fi
    fail 'Check the existing interactive session and start the requested services there.'
fi
code_ready=
ssh_ready=
while IFS= read -r line; do
    [[ $line =~ ^T4_READY\ (code-server|sshd)\ r[0-9]+n[0-9]+\ [0-9]{4,5}\ [0-9]+$ ]] || fail 'Invalid reuse response; no new job was started.'
    read -r _ ready_service node remote_port job_id <<< "$line"
    port "$remote_port"
    case $ready_service in
        code-server) [[ -z $code_ready && $service != sshd ]] || fail 'Unexpected code-server reuse response.'; code_ready=$line ;;
        sshd) [[ -z $ssh_ready && $service != code-server ]] || fail 'Unexpected sshd reuse response.'; ssh_ready=$line ;;
    esac
done <<< "$reuse"
case $service in
    both) [[ -n $code_ready && -n $ssh_ready ]] || fail 'Incomplete reuse response.'
          read -r _ _ code_node _ code_job <<< "$code_ready"
          read -r _ _ ssh_node _ ssh_job <<< "$ssh_ready"
          [[ $code_node == "$ssh_node" && $code_job == "$ssh_job" ]] || fail 'Services belong to different allocations.' ;;
    code-server) [[ -n $code_ready ]] || fail 'Incomplete reuse response.' ;;
    sshd) [[ -n $ssh_ready ]] || fail 'Incomplete reuse response.' ;;
esac
stamp 'Reusing the existing services; no new allocation.'
source "$(dirname "$0")/../lib/forward-ready.sh"
exit $?
