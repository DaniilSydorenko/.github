# Private control plane — minimal migration plan (#232)

> **Revision 2026-12-05 supersedes the sections below** where they differ (engine copy, handover, rollback, approval gate). Older text is kept for history.

## Revision 2026-12-05

**Engine delivery.** The private control repository holds only workflows, a repository policy file and its own documents. Its workflows check out this engine at a reviewed, pinned `main` commit. No second copy is maintained.

**Engine changes.** Private targets are served only by the private plane (`cursor_queue.visibility_refused`); unknown visibility is refused everywhere. A private target also needs an entry in the policy file named by `AI_ENG_REPOSITORY_POLICY` (`repository_policy.py`): default branch, required checks, merge policy, launch and repair limits, denied paths. The policy only narrows; it is checked at submit and again before every dispatch.

**Approval gate.** Environment *required reviewers* are available for private repositories only on GitHub Enterprise ([GitHub docs](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)). Decided 2026-12-06: the private plane requires a signed owner authorization instead; contract, signing instructions, threat model and residual risks are in [PRIVATE_APPROVAL_GATE_232.md](PRIVATE_APPROVAL_GATE_232.md).

**Handover** (`lease_handover.py`, workflow `ai-eng-lease-handover.yml`):

1. Public lease `IDLE`; queue complete or stopped; no running task.
2. Disable the public tick and delivery workflows.
3. `freeze` with the reviewed lease commit. A `MOVED` marker makes every public lease reader stop; runs holding an older snapshot lose the non-forced ref update.
4. Private plane `adopt` with the marker commit: same replay ledger, revision + 1, no queue copied. Safe to repeat after an interruption.
5. Remove the public Cursor and writer credentials; revoke the old Cursor key at the provider; remove the writer App's lease bypass here.

Freeze comes first, so there are never two writable leases.

**Rollback.** Before `freeze`: nothing to undo. After `adopt` and before any private launch: freeze the private lease, then public `adopt`. After a private launch the return handover is **refused**: request ids are derived from repository and issue number, so publishing their hashes would disclose private issue numbers. Fix forward in the private plane instead.

**Offline evidence:** `test_lease_handover.py`, `test_owner_authorization.py`, `test_private_control_plane.py` (includes a real tick lifecycle under the private identity with owner merges and no merge credential). None of this is live proof.

## Original plan (2026-11-28)

Status: **architecture approved by the owner (2026-11-28); private repository creation approved. Credentials, secret transfer, App permission changes, live-state migration and dispatch-route switching each still need explicit owner approval of the concrete operation.**
Proposed repository: `DaniilSydorenko/engineering-autopilot` (private). This public repository must not store or log metadata of private target repositories (issue numbers, paths, branches, PRs, SHAs, task text).

## Principle

Move the *execution state and logs* for private targets, not the engine design. Preserve the existing engine (`cursor_delivery_cycle`, `cursor_queue`, `github_ref_lease`, managed launch), **one global lease**, the replay-hash history and every authorization boundary.

## Steps (each gated)

| # | Step | Gate |
|---|---|---|
| 0 | Owner decision: approve the private repository and its owner-only environment | owner |
| 1 | Create the private repository, App installation, protected lease ref ruleset and `ai-eng-lease-owner`-equivalent environment; copy the engine files unchanged (same tests) | owner (new infrastructure, credentials) |
| 2 | Read-only parity check: private repo reads the existing lease document (IDLE r41 or later) and the 8+ replay hashes; compare digests, no write | none beyond step 1 |
| 3 | **Disable the old dispatch route in this public repository**: remove `ai-eng-cursor-delivery` dispatch and the Cursor key from its environment, read back that no POST path remains | owner (security change) |
| 4 | Move the global lease ref and replay history to the private repo in one CAS-bound handover: public lease set to a terminal `MOVED` marker, private lease continues the revision chain and hash list; never two writable leases | owner |
| 5 | Enable the private dispatch route; protected submit/readback with zero POST; then the first private queue | owner (first private launch) |
| 6 | Public repo keeps only public-target queues if the owner wants them, through the same private control plane (a single route) | owner |

## Invariants

- Exactly one writable lease at any time; handover is atomic from the engine's view (old route disabled **before** the new one is enabled).
- Replay history is carried over verbatim and verified by digest; no request id is reusable.
- Private metadata appears only in the private repository (refs, Actions logs, inputs). Public inputs list public targets only (#228).
- Budget, approval, scope, exact-head CI and owner-merge gates are unchanged; `UNKNOWN` cost stays `UNKNOWN`.
- Rollback before step 4: delete the private repo, no public change. After step 4: re-handover by the same CAS procedure, with the old route still disabled.

## Open owner decisions

1. Approve repository name and visibility (step 0).
2. App/credential provisioning for the private repo (step 1).
3. Cutover window for the old-route disable (step 3).

## Exact credential requirements (private repository `DaniilSydorenko/engineering-autopilot`)

Principle: least privilege, one credential per purpose, none shared with this public repository after cutover. **Nothing below is created or transferred until approved as a concrete operation.**

| Credential | Where it lives | Scope / permission | Why |
|---|---|---|---|
| Lease-writer GitHub App (new installation or new App) | private repo, environment `ai-eng-lease-owner` (required reviewer = owner, deployment branch `main` only): `AI_ENG_WRITER_APP_ID`, `AI_ENG_WRITER_APP_PRIVATE_KEY` | repository-scoped to `engineering-autopilot` only; **Contents: write** (lease ref advance, non-forced); Metadata: read | Only the controller writes the protected lease ref; same CAS rules |
| Target-repository read token (App installation) | private repo, read-only job environment | per target repository: **Contents: read, Pull requests: read, Issues: read, Checks: read, Administration: read** (branch rules); no write | Preparation, acceptance and queue validation are GET only |
| Cursor API key | private repo, environment `ai-eng-lease-owner` for launch; separate read-only environment `cursor-readonly-preflight` for GET probes | account-scoped key (cannot be narrower); spend limit set by the owner | Launch and read-only inventory |
| Ruleset audit token | private repo, read-only environment | Administration: read on `engineering-autopilot` | Verify the lease-ref ruleset |
| Owner attestations | private repo environment variables (same names as today) | n/a | Unchanged gates |

Not required and must not be created: a database, any write token on target repositories (merges stay owner-only until #231 activation; the App never gets merge rights in this plan), a shared secret with the public repository.

## Code changes the migration needs (reviewed PR, before step 1)

The engine hard-codes the control repository in `cursor_protected_dispatch.py`, `cursor_tasks.py`, `openhands_164_live_wiring.py` and `openhands_lease_admission_adapter.py`. Parametrize `CONTROL_REPO`/`LEASE_REPO` through one reviewed constant, remove `ALLOWED_REPOSITORIES` private-target refusal only inside the private deployment (a build/config flag, default fail-closed), keep every existing test, and add tests that the public deployment still refuses private targets. Public inputs, refs and logs must never carry private task metadata; the private workflows use their own inputs.

## Exact migration sequence with evidence per step

1. Owner approves repository and environment settings (done: repository creation approved).
2. Create the private repository (owner) and branch protection; read back settings.
3. Parametrize the engine (PR here, public-safe, no private data); CI green.
4. Create the App/installation and environments with the table above (owner action); read back permissions.
5. Copy the engine to the private repository unchanged; run its offline tests there.
6. Read-only parity: private job reads the existing public lease document, compares digest and replay hashes; zero write.
7. **Disable** the public delivery dispatch (remove the Cursor key and writer App key from the public environment; readback) — before anything below.
8. Atomic handover: public lease receives a terminal `MOVED` marker; private lease starts at the next revision with the identical replay-hash list; verify count and digest.
9. Enable the private delivery workflow; protected `submit-queue`/readback with zero POST.
10. First private queue only after the owner approves its exact specification.

Rollback until step 8: delete the private repository, no public change. After step 8: reverse handover by the same CAS procedure; the disabled route stays disabled.


## Status and single owner checklist (2026-11-28)

Done in this public repository: engine parameterization (`control_plane.py`; one reviewed constant, fail-closed, private targets accepted only when the running repository is exactly `DaniilSydorenko/engineering-autopilot`).

Owner checklist (each item is a concrete operation needing explicit approval; nothing is created, transferred or switched before then):

1. [ ] Create private repository `DaniilSydorenko/engineering-autopilot` (creation already approved in principle), default branch `main` protected (PR review, required `offline-tests`).
2. [ ] Environments in it: `ai-eng-lease-owner` (required reviewer = owner, `main` only), `cursor-readonly-preflight`.
3. [ ] Lease-writer GitHub App installation limited to that repository: Contents write, Metadata read; target-read installation with the read-only permissions in the credentials table; ruleset audit token (Administration read).
4. [ ] Secrets: App id/private key, Cursor API key (spend limit set), owner attestations as environment variables.
5. [ ] Cutover window for steps 7-8 (disable public route first, atomic CAS handover, replay-hash list verified by digest).

After items 1-4, the next engineering step is copying the engine unchanged and running its offline tests there, then the read-only parity check.
