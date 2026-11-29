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

## Option B — implementation (owner selected 2026-11-28; PR requires owner review, not active until merged and the environment exists)

- **Authority:** `submit-queue` with `approval: "batch"` (needs `continuation: sequential`, `ttl_hours <= 24`) records `policy.approval` inside the digest-bound spec, written only by the reviewer-gated run. Removing or changing it changes the digest and invalidates the batch.
- **Tick** (`ai-eng-batch-tick.yml`, schedule every 30 min + manual): job `gate` is read-only, has no environment and no secret except the read-only `GITHUB_TOKEN`; job `tick` runs only if the gate says `act`, in environment `ai-eng-batch-owner`, and re-evaluates `cursor_batch_tick.tick_gate` from the live queue before every dispatch.
- **Trusted identity** (`trusted_tick_env`): this repository, `refs/heads/main`, this exact workflow ref, event `schedule`/`workflow_dispatch`, first attempt, tick operation. Pull-request, comment, fork, other-workflow and rerun triggers are NO-OP (tests).
- **Bounds enforced at every tick:** batch policy, owner-reviewed authorization (`ai-eng-lease-owner` run by the owner), unexpired, control not STOPPED, head PENDING with dependencies DONE, launch limit, strict order, single lease. PAUSED lets an in-flight task finish verification but blocks any new launch; STOPPED blocks every tick.
- **Recovery:** unchanged engine (reconcile DISPATCHING, replay ledger, BLOCKED on unrecorded outcomes); a tick after any interruption resumes from lease + queue, never re-POSTs.
- **Concurrency limitation:** the shared group serializes runs and `cancel-in-progress` is false, so a `control-queue stop` dispatched while a tick runs waits until the tick ends (<= 25 min); GitHub keeps only the newest pending run per group. The stop is then effective before any further dispatch. No provider cancellation is claimed. Moving control writes out of the group (CAS-safe) is a separate owner decision.
- **Not done / owner-only:** create environment `ai-eng-batch-owner` (deployment branch `main`, secrets/variables as listed in #232), approve this PR, then a batch spec for a live two-task run on real engineering issues.
