#!/bin/bash
# Wait for the readdisk.py server to start (mode "server") or for a job to finish (mode "job <name>").
# Exits early if the server exits. Prints the status line and the new log lines at the end.
# Usage: wait_job.sh server [timeout_min] | wait_job.sh job <name.json> [timeout_min]
# Env: RESCUE_DIR - Git Bash path of the folder with image, mapfile and jobs (default /e/toshiba_rescue)
D=${RESCUE_DIR:-/e/toshiba_rescue}
J=$D/jobs; L=$D/readdisk.log; S=$D/readdisk_status.txt
mode=$1
if [ "$mode" = server ]; then tmo=${2:-10}; else name=$2; tmo=${3:-60}; fi
start_lines=$(wc -l < "$L" 2>/dev/null || echo 0)
for i in $(seq 1 $((tmo * 6))); do
  new=$(tail -n +$((start_lines + 1)) "$L" 2>/dev/null)
  if [ "$mode" = server ] && echo "$new" | grep -qE 'SERVER: (sector 0|first read failed|expected exactly)|crashed'; then
    echo "SERVER STARTED/ANSWERED"; break
  fi
  if [ "$mode" = job ] && [ -f "$J/$name.done" ]; then
    echo "JOB DONE: $(cat "$J/$name.result.txt" 2>/dev/null)"; break
  fi
  if echo "$new" | grep -qE 'SERVER: (crashed|disk is gone|QUIT|interrupted)'; then
    echo "SERVER EXITED"; break
  fi
  sleep 10
done
[ "$i" = $((tmo * 6)) ] && echo "TIMEOUT after $tmo min"
echo "--- status: $(cat "$S" 2>/dev/null)"
echo "--- new log lines:"
tail -n +$((start_lines + 1)) "$L" 2>/dev/null | grep -vE '^\S+ \S+   read error' | tail -30
echo "--- read errors in this period: $(tail -n +$((start_lines + 1)) "$L" 2>/dev/null | grep -c '   read error')"
