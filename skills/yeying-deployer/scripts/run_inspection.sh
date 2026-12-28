#!/usr/bin/env bash
# One non-interactive invocation. Scheduling belongs to the host.
set -euo pipefail
umask 077

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ $# -gt 0 && $1 != -* ]]; then
  set -- --config "$1" "${@:2}"
fi
exec python3 -B "${script_dir}/deployer_workflow.py" scheduled "$@"
