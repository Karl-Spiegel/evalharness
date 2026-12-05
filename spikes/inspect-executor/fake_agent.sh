#!/usr/bin/env bash
# A stand-in for one long codex exec: log start and end, sleep in a child process, answer.
# Usage: fake_agent.sh SECONDS CASE_ID LEDGER [OUTFILE]
set -euo pipefail
echo "start $2 $$ $(date +%s.%N)" >> "$3"
sleep "$1"
answer="ANSWER $2 at $(git rev-parse --short HEAD) clean=$(git status --porcelain | wc -l)"
if [[ -n "${4:-}" ]]; then echo "$answer" > "$4"; else echo "$answer"; fi
echo "end $2 $$ $(date +%s.%N)" >> "$3"
