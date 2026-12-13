#!/usr/bin/env bash
# Keep one open issue labelled provider-check in step with the weekly provider check.
#   OUTCOME  the check step's outcome (success or failure)
#   RUN_URL  the workflow run, linked from every issue text
# Reads the check's report from report.md. A failure opens the issue (assigned to the
# maintainer) or comments on the open one; a success closes the open one with a comment.
set -euo pipefail

label="provider-check"
assignee="xuguang-ai"
today="$(date -u +%Y-%m-%d)"

open="$(gh issue list --label "$label" --state open --json number --jq '.[0].number // empty')"

body="$(mktemp)"
if [ -f report.md ]; then
  cat report.md > "$body"
else
  echo "The provider check stopped before it wrote a report." > "$body"
fi
printf '\nRun: %s\n' "$RUN_URL" >> "$body"

if [ "${OUTCOME:-}" = "failure" ]; then
  if [ -n "$open" ]; then
    gh issue comment "$open" --body-file "$body"
  else
    gh label create "$label" --color B60205 \
      --description "The weekly provider check failed" --force
    gh issue create --title "Provider check failed ($today)" --label "$label" \
      --assignee "$assignee" --body-file "$body"
  fi
elif [ -n "$open" ]; then
  gh issue comment "$open" --body "Every provider and the mirror answer again ($today). Run: $RUN_URL"
  gh issue close "$open"
fi
