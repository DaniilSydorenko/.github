#!/usr/bin/env bash
# Read-only: should a bounded-batch tick yield to the owner delivery/control workflow? (#230)
# Yields (clear=false) when a delivery run is queued/waiting/pending, or when the newest
# CANCELLED delivery run is newer than the newest SUCCESSFUL one. A cancelled control command
# (for example a stop displaced by concurrency) is therefore never forgotten: ticks stay off
# until the owner reconciles it with any successful delivery run (re-issue stop, or pause).
# Needs GH_TOKEN with actions: read and GITHUB_REPOSITORY; writes clear= to GITHUB_OUTPUT.
set -euo pipefail
base="repos/${GITHUB_REPOSITORY}/actions/workflows/ai-eng-cursor-delivery.yml/runs"
n=0
for st in queued waiting pending; do
  c=$(gh api "${base}?status=${st}&per_page=1" --jq '.total_count')
  n=$((n + c))
done
cancelled=$(gh api "${base}?status=cancelled&per_page=1" --jq '.workflow_runs[0].created_at // ""')
success=$(gh api "${base}?status=success&per_page=1" --jq '.workflow_runs[0].created_at // ""')
if [ -n "$cancelled" ] && { [ -z "$success" ] || [[ "$cancelled" > "$success" ]]; }; then
  n=$((n + 1))
  echo "unreconciled_cancelled_delivery_run=${cancelled}"
fi
echo "delivery_runs_blocking_tick=${n}"
echo "clear=$([ "$n" -eq 0 ] && echo true || echo false)" >> "$GITHUB_OUTPUT"
