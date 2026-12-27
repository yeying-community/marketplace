#!/usr/bin/env bash
# One cron invocation. Only the host operator manages the schedule.
set -euo pipefail
umask 077

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ $# -gt 0 && $1 != -* ]]; then
  set -- --config "$1" run "${@:2}"
else
  set -- run "$@"
fi
exec python3 "$script_dir/catalog_cycle.py" "$@"
