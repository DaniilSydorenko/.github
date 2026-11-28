# Private control plane — minimal migration plan (#232)

Status: **plan only. Nothing is provisioned or migrated until the owner explicitly authorizes each step.**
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
