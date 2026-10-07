#!/usr/bin/env bash
# Run on the starting PC; the helper executes on the TSUBAME login node.
source "$(cd "$(dirname "$0")" && pwd)/common.sh"
ssh -o ConnectionAttempts=1 "$T4_LOGIN" "bash -lc 'bash \"\$HOME/.local/share/t4-connection/remote/stop-interactive\"'"
