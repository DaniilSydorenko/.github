# #230 — Bounded-batch authorization: design for owner review

Status: **proposal; nothing here changes `ai-eng-lease-owner` or any workflow.** Existing reviewer protections stay until a replacement is explicitly approved.

## What is already implemented and tested (offline, deterministic provider simulation)

- Batch authorization bound to the spec digest and the reviewer-gated submit run (repository, order, paths, model, `max_launches`, `max_repairs`, risk, integration, continuation, `expires_at`); any spec change invalidates it.
- Queue control `pause` / `resume` / `stop` (stop is terminal, works while a run holds the lease; never claims provider cancellation). Paused/stopped/expired queues never dispatch.
- Sequential continuation inside one approved run (`continuation: sequential`), launch limit, in-order dispatch without skips or duplicates.
- Restart recovery: crash after dispatch before RUNNING persisted, crash after release before DONE persisted (replay-ledger proof, queue goes BLOCKED, never re-launches), ambiguous create is reconciled without a second POST.
- Shared `ai-eng-single-live-executor` concurrency group (no cancel-in-progress) plus the singleton lease.
- Live evidence: submit run 46181346461, read-back 46181727409, protected stop 46182032360 (zero Cursor POST).

## Remaining gap: who approves each *run*

An environment approval covers exactly one job run. One run is bounded (`MAX_STEPS_PER_RUN = 10`, 50 min). Options:

| | A. Status quo, one approval per `advance` run | B. Reviewed bounded-batch environment |
|---|---|---|
| Mechanism | owner approves each `advance`; `sequential` chains dispatch → observe → verify (and the next task) inside one run | new environment `ai-eng-batch-owner` without per-run reviewers, deployment branch `main` only, plus a tick workflow (schedule / `workflow_run`) that acts only when the queue is ACTIVE, unexpired and its digest equals the authorization |
| New privilege | none | removes the human gate at execution; compensated by the submit-time authorization (≤ `max_launches`, ≤ 24 h, fixed paths, kill switch = `control-queue stop`, which stays reviewer-gated) |
| Fits #230 acceptance | two tasks only if both fit one run's step/time budget; otherwise a second approval | yes, without owner commands between tasks |
| Risk | lowest | a compromised `main` could drive an authorized batch; mitigations: required PR review on `main`, CODEOWNERS on workflows, the batch bounds above |

**Recommendation:** keep A for the first live two-task acceptance on real engineering issues (no protection change, no new infrastructure). Decide B only if A's step/time budget proves insufficient or owner chooses unattended operation; B needs its own reviewed PR and an explicit owner approval. Event trigger (`pull_request: closed` in the target) is part of B, not of A.

## Owner decision requested (one line)

Confirm A for the live acceptance run (queue spec to be supplied separately, public target, owner-chosen issues), or request B as a separate reviewed PR.
