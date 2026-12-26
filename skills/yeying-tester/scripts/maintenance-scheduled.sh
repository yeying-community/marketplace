#!/usr/bin/env bash
set -u
umask 077

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
config=${1:-/root/.config/yeying/tester/maintenance.json}
result_file=$(mktemp "${TMPDIR:-/tmp}/yeying-tester-scheduled.XXXXXX")
trap 'rm -f "$result_file"' EXIT

set +e
/usr/bin/python3 "$script_dir/maintenance.py" --config "$config" run >"$result_file" 2>&1
run_status=$?
set -e
cat "$result_file"

set +e
/usr/bin/python3 "$script_dir/maintenance_notify.py" --config "$config" \
    --exit-code "$run_status" --result-file "$result_file"
notify_status=$?
set -e

if (( run_status != 0 )); then
    exit "$run_status"
fi
if (( notify_status != 0 )); then
    echo "Maintenance completed, but its Feishu report was not delivered." >&2
    exit 3
fi
exit 0
