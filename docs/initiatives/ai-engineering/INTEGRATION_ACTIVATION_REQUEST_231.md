# #231 — Activation request for low-risk automatic integration and bounded repair

Status: **mechanisms merged, INACTIVE.** `AUTO_INTEGRATION_ACTIVE = False`; nothing below is enabled by merging this document.

## What exists (all offline-tested, none wired to a live write path)

| Mechanism | Where | Security properties |
|---|---|---|
| Decision (`AUTO_MERGE_ELIGIBLE` / `OWNER_REQUIRED` / `WAIT` / `STOP`) | `cursor_integration_policy.integration_decision` | Risk from the PR's actual files (never issue text); every gate must hold: queue ACTIVE and unexpired, policy `low_risk_auto`, exact-head required checks SUCCESS, branch protection verified, files ⊆ queue `allowed_paths`, ≤ 12 files, no high-risk path (workflows, CODEOWNERS, lockfiles, auth/secret/payment/migration/infra...), regression test present when tests are in scope. |
| Report in verify step | `cursor_delivery_cycle.integration_report`, `repair_report` | Report-only today. |
| Exact-head merge | `cursor_integration_exec.merge_exact_head` | Requires `may_merge` (policy activated), re-reads PR open and head == bound head, re-checks file scope, sends `sha=<head>` so GitHub itself refuses if the head moved, squash only, at most one attempt, no retry. |
| Bounded repair accounting | `cursor_queue.record_repair`, `repair_decision` | Write-ahead (+1 persisted before any launch), never above authorized `max_repairs` (≤ 1), idempotent by repair request id, spec/authorization untouched, only for the RUNNING task, only after a terminal provider state, never for scope drift or rejection. |

## What activation would require (owner-only, none done)

1. A **target-repository write credential** limited to merging PRs (e.g. App installation with Pull requests: write on the target) — does not exist; the App must still never get Contents write on the target default branch.
2. A reviewed change that (a) wires `merge_exact_head` behind `AUTO_INTEGRATION_ACTIVE = True` after `integration_report` says eligible, (b) only for queues submitted with `integration: low_risk_auto` (digest-bound, reviewer-gated), (c) records the merge SHA in progress evidence.
3. Repair launch (a paid Cursor run) additionally needs an explicitly budgeted authorization; the accounting above makes the budget enforceable but does not itself launch.

## Evidence to attach at activation time

Exact-head CI of the activation PR; a dry-run on a real queue showing `integration_report` = `AUTO_MERGE_ELIGIBLE` with `may_merge: false` (inactive); the branch-protection read-back of the target; confirmation that high-risk paths in a test PR yield `OWNER_REQUIRED`.

## Decision requested (one line)

Approve, or defer, creating the target merge credential and the activation PR. Until then every merge stays owner-only.
