#!/bin/sh
# Per day, for the project checkout in the current folder: issues closed (and how many by a merged PR), and the
# `check` workflow's runs and failures. Needs gh. Usage: docs/baseline/github_per_day.sh 2026-11-17 2026-12-06
from=$1; to=$2
echo "issues: day closed by_PR not_planned"
gh issue list --state closed --search "closed:$from..$to" --limit 3000 \
  --json closedAt,closedByPullRequestsReferences,stateReason \
  -q '.[] | [.closedAt[:10], (.closedByPullRequestsReferences|length), .stateReason] | @tsv' |
  awk -F'\t' '{t[$1]++; if($2>0) p[$1]++; if($3=="NOT_PLANNED") n[$1]++} END{for(k in t) print k, t[k], p[k]+0, n[k]+0}' | sort
echo "check runs: day runs failed"
gh run list --workflow check --created "$from..$to" --limit 3000 --json createdAt,conclusion \
  -q '.[] | [.createdAt[:10], .conclusion] | @tsv' |
  awk -F'\t' '{r[$1]++; if($2=="failure") f[$1]++} END{for(k in r) print k, r[k], f[k]+0}' | sort
