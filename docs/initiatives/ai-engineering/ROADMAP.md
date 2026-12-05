# AI Engineering Ecosystem — Nine-Phase Roadmap v2

**Status:** OWNER RESEARCH INITIATIVE / NON-ENFORCING / PILOTS 01–03 ACCEPTED / EXECUTION READINESS UNPROVEN  
**As of:** 2026-12-05. Operational completion in progress; the canonical status table is [DELIVERY_PLAN_164.md § Operational completion checklist](DELIVERY_PLAN_164.md#operational-completion-checklist). Everything below the first dated section is **history**. Earlier dated sections below are preserved history.  
**Owner:** Daniil (personal engineering initiative; not GitHub HQ or a scheduled Autopilot worker)  
**Canonical strategy for this initiative only:** this file. Product, GitHub HQ, Control Plane, and worker roadmaps keep their own authorities.  
**Related:** [Operating Rules](OPERATING_RULES.md) · [Budget & Measurement](BUDGET_AND_MEASUREMENT.md)

## 2026-12-05 — Engine-first operational acceptance (current)

Owner priority: finish and prove the engine before UI work. No new architecture or parallel executors. The original five-issue LADVERO acceptance remains the production milestone.

- Haversine queue `haversine-acceptance-001`: #237 and #238 DONE, PRs #241 and #242 merged by the dedicated Merge App. #261 fixed sequential handoff and was live-proven by run 47543355525.
- #239 PENDING: run 47543355525 stopped before provider POST with `provider_or_ref_changed_after_lease`. Lease IDLE r62; request fingerprint already consumed. Do not retry blindly or remove replay history. Fix pre-POST reservation recovery with regression coverage and reconcile the existing request safely.
- Next: prove #239, verify queue completion and lease/replay evidence, then private control-plane cutover and bounded LADVERO acceptance. Verify scheduled execution separately; manual ticks do not prove cron.
- UI (#233) deferred until engine acceptance. Keep existing controls; no additional provider, database or orchestration architecture.
- Owner actions: only concrete credential/cutover decisions and new bounded paid authorization. Engineering: code, tests, CI, evidence and documentation. No claim of production readiness until live acceptance.

## 2026-11-28 — Operational completion started (historical)

- **Frozen phases** (owner-approved roadmap): queue #226 → preparation #229 → autonomous execution #230 → merge and repair #231 → multi-repo, private control plane and latency #232 (+ #120) → control contract and UI #233 → final five-issue acceptance #234.
- **Queue (#226):** core merged (#227). Wiring (#228) is green and waiting for the owner merge.
- **Privacy correction:** private targets (`listing-kit`, `engineering-handbook`) are refused on the public HQ control plane. #232 holds the owner decision on a private control plane.
- **Mode:** Maximum Safe Throughput. Several sequential PRs per session, one writer, and owner gates unchanged.

## 2026-11-28 — Milestone: two consecutive managed tasks accepted (#207)

- **Second task:** Haversine #235 → one dispatch → PR #236 (3 files, real fix plus Vitest regressions, 10/10 checks) → owner merge `0de9a82` → `RELEASED` → lease `IDLE` r41. No infrastructure repair was needed. Tokens 1,377,248; cost `UNKNOWN`.
- **Closed:** #207, #108 (rulesets verified), #154 (superseded).
- **Open:** #120 (2 of 3 measured runs).
- **Next:** operational completion per the owner-approved roadmap. Phase 1 is a durable, owner-controlled ordered queue, reusing the lease, CAS, replay and admission mechanisms.

## 2026-11-28 — Milestone: first managed Cursor task accepted (#206)

- **Flow:** Haversine #220 → one Cursor dispatch → PR #234 (exact head `9f1c199`, docs only, CI green) → owner squash merge `7760a2f` → `RELEASED` → lease `IDLE` revision 35, with replay hashes preserved.
- **Defects found and fixed during the live run:** #218 (no `startingRef` echo), #219 (token usage), #220 (release after a squash merge).
- **Tokens:** 733,626 total; charged cost `UNKNOWN`. The model variant is not verifiable through the API.
- **#207:** next task Haversine #235, a real V2 options-validation defect with Vitest regressions. Task admission is a Draft PR awaiting owner review. No agent launched.

## 2026-11-28 — Cursor admission: preflight CLEAR, owner decisions recorded

- **`main`:** `6e6840e`. Activation OFF. Lease `IDLE` rev 29 (`df36411`).
- **Approval-free read-only preflight** [46072375294](https://github.com/DaniilSydorenko/.github/actions/runs/46072375294) succeeded with no approval: key OK, `composer-2.5` offered, account-wide inventory `CLEAR` (282 agents), `missing_excluding_attestations=[]`, no POST. Making it reach that point took #214–#216 (STOP detail, one GET retry, 15-minute timeout).
- **Resolved:** `NO_EXTERNAL_BILLING`, `SINGLE_LAUNCH_ROUTE`, the #120 budget bound and `composer-2.5` cost (owner decisions, 2026-11-27).
- **Open (owner-only):**
  - Set `CURSOR_KEY_ACCOUNT_SCOPE` (evidence in hand).
  - Accept or reject the subagent residual risk for #220 (#213). The Cursor API exposes no subagent control.
  - Approve the privileged dry run, which closes #205.
  - GO #220.

## 2026-11-27 — Cursor managed pilot: verified baseline, approval tiers, final sequence

**Status: ADMISSION IN PROGRESS / ACTIVATION OFF.** The canonical, current plan is [DELIVERY_PLAN_164.md](DELIVERY_PLAN_164.md). This entry summarizes it; it is not live authorization.

- **Verified:**
  - Protected dry run [46058665166](https://github.com/DaniilSydorenko/.github/actions/runs/46058665166) stopped at `owner_activation_not_enabled` with no POST and no lease write.
  - The Cursor key authenticates (`GET /v1/me`).
  - `GET /v1/models` lists `composer-2.5` and no longer lists `composer-2`, so the task is repinned (#210).
  - The lease is `IDLE`, revision 29.
  - The workflow self-test stays valid with activation ON (#209).
- **Approval tiers** (smallest change on existing workflows):
  - *Read-only preflight:* `ai-eng-cursor-api-probe.yml` in environment `cursor-readonly-preflight`. No reviewer, no App or lease-writer credentials, no POST path, no attestations.
  - *Privileged lifecycle:* `ai-eng-cursor-delivery.yml` in reviewer-gated `ai-eng-lease-owner`. One approval covers a bounded dispatch→observe→verify chain, with at most one dispatch per run, stopping at the first owner decision.
  - *Owner-only:* activation, attestations, budget and model cost, security/ruleset changes, merge and reject.
- **Remaining owner blockers:**
  - Attestations not yet set: account scope (can be cross-checked against the read-only inventory), external billing, launch-route exclusivity (operational commitment plus technical detection), and subagents (a provider control may not exist; a pilot-only accepted-risk policy, bound to #220, is a Draft PR awaiting owner review).
  - The #120 per-run budget decision.
  - `composer-2.5` cost approval at GO.
  - The activation PR.
- **Budget distinction:** included usage is an account ceiling. Token consumption is measured after the run. Charged cost is `UNKNOWN`. There is no per-run cap.
- **Sequence:** read-only preflight → attestations → privileged dry run (#205) → activation PR and GO → one managed #220 E2E (#206) → sequential next task (#207).

## 2026-10-30 — Dedicated App owner-only read-only preflight implemented (no live authority)

Same [PR #143](https://github.com/DaniilSydorenko/.github/pull/143) now includes `app_writer_provenance.py`, strict negative tests and an **opt-in, owner-only, default-branch `workflow_dispatch`** job within existing `ai-eng-singleton-verify.yml`. The job is **off by default**. When separately owner-configured with a protected `ai-eng-lease-owner` environment and a dedicated GitHub App, it would mint a temporary one-repository `contents:read` installation token through the official GitHub action, GET-check App ID/slug/owner/permissions and exact repo scope, then auto-revoke the token. All outcome fields explicitly deny lease writes and Cursor launches.

This does **not** yet prove token custody, protected `main`, an effective App bypass, or real atomic-CAS. Before adding an App private key to Actions, HQ **must first close the trusted-default-branch/security decision [#108](https://github.com/DaniilSydorenko/.github/issues/108)**. The detailed [owner setup handoff](APP_WRITER_OWNER_SETUP.md) spells out permissions, environment secret, non-secret variables and stop/rollback. Do not hand credentials to the ChatGPT conversation or put private data in public GitHub. No second scheduler, no Cursor POST, no extra worker.

## 2026-10-30 — Two lease rulesets saved; writer identity remains the P0 gate

**Verified directly via GitHub ruleset detail GETs (2026-10-30, repo owner personal User):**

| Rule | Ruleset ID | Exact target | Rules | Bypass | Enforcement |
| --- | ---: | --- | --- | --- | --- |
| `ai-eng-lease-writer` | [26090757](https://github.com/DaniilSydorenko/.github/rules/26090757) | `refs/heads/ai-eng-cursor-lease-v1` | `update` only | `[]` | `disabled` |
| `ai-eng-lease-immutable` | [26170483](https://github.com/DaniilSydorenko/.github/rules/26170483) | Same exact ref | `deletion` + `non_fast_forward` | `[]` | `disabled` |

**Status: CONFIG_PREPARED, NOT ENFORCED.** The branch remains unprotected; the launch kill switch stays false. This is real saved GitHub configuration, not a live atomic-exclusion test. The existing [#143](https://github.com/DaniilSydorenko/.github/pull/143) candidate probe now separately reports a non-authorizing `PREPARED` state for this exact disabled setup and retains `CANDIDATE` only for active matching rules plus an owner-attested App ID. Neither grants a Cursor launch.

### Writer identity decision — require custody evidence, not a recognizable brand

The owner-visible bypass picker offers installed apps including **Cursor** and **ChatGPT Codex Connector**. **Do not grant either app bypass just because it is listed.** A third-party agent App may write through many independent agent sessions, and a user-facing connector is not an unattended job identity. Neither has been proven to be the uniquely controlled CAS lease writer. This is a provenance/security decision, not a preference for one LLM vendor.

**Preferred smallest enforceable option for review, not approved provisioning:** a dedicated narrowly scoped GitHub App (or an existing App only if independent evidence proves *equivalent exclusive ownership*) authorized to mutate only the singleton ref through one trusted controller transaction. GitHub App installation permissions are generally repository-level, not ref-level: the effective rulesets, workflow/secret custody and the actual runner must jointly constrain the writer. Owner must review App creation/installation, `Contents: write` scope, exact repository selection, installation-token custody/expiry, authorized trusted workflow and environment secrets, and any route that could issue a second token or launch Cursor outside the controller. **Do not create or install an App automatically.**

**Why not simply bypass with `GITHUB_TOKEN`?** A workflow token is issued per GitHub Actions job and is not in itself an *exclusive* controller identity; write permission can be granted to other workflows in the same repo by workflow configuration. Do not assume that GitHub Actions infrastructure, an App name in a menu, or read-only connector availability proves a singleton writer. Official provider details: [GitHub Actions token](https://docs.github.com/en/actions/concepts/security/github_token), [App installation tokens in workflows](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/making-authenticated-api-requests-with-a-github-app-in-a-github-actions-workflow), [Ruleset bypass](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository).

**Next non-paid engineering task:** verify the operator-controlled writer/App token path as a *read-only design* against existing `GitHubRefStore` and `managed_cursor_launch`, document minimum App credentials and negative tests, and produce the exact owner UI decision. Only after owner approval, safely activate the isolated rulesets, then perform real positive fast-forward and negative unauthorized force/reset/delete tests. Even effective rulesets must NOT be treated as a proven global Cursor-account singleton until agent inventory and all launch paths have independent guarantees.

**No immediate owner action needed:** both rulesets stay `Disabled`. Do not select Cursor/Codex bypass, turn on provider spending, enable launch kill switch, or merge #143 solely on this configuration readback.

## 2026-10-28 — Activation-critical path (owner request + LADVERO audit)

**Current decision: CONDITIONAL NO-GO for unattended execution.** Keep the existing nine phases as a research/evidence history; **do not make all nine phases prerequisites for one bounded live pilot**. Prioritize these three operating levels and their verifiable exit gates instead. This is an initiative-only live delta, **not** a new scheduler, second orchestration service, control-plane takeover, product roadmap or blanket domain authorization.

### Level 1 — Owner-mediated execution: VERIFIED, already usable

- Existing real GitHub → Cursor Cloud transport and owner-reviewed Issue → scoped work → PR → exact-head CI → authorized merge have been demonstrated. LADVERO also operates its own private read-only post-CI integration observer; it **does not dispatch Cursor or accept private product work for HQ**.
- Preserve existing-PR-first, one branch writer, diff/CI/Secret Scan and domain-specific deployment/device/AI/security gates. Issue comments invoking Cursor are **dispatch requests**, not evidence that the provider created an agent. Inspect the bot/provider session before claiming STARTED.
- No new Ladvero-local controller, new central tracking DB, general-purpose agent queue or periodic paid model wake-up.

### Level 2 — One **bounded managed** live pilot: BLOCKED on explicit preflight

| Gate | Evidence / current state | Exit for a single run |
| --- | --- | --- |
| Global singleton state | Central `ai-eng-cursor-lease-v1` exists and reads `IDLE`, but `protected:false`; rulesets read as empty on 2026-10-28 | Provider-enforced exactly one authorized App writer; no force/reset/deletion path; verify real positive fast-forward CAS and negative unauthorized/forced mutation attempts |
| Personal-repo ruleset feasibility | [PR #143](https://github.com/DaniilSydorenko/.github/pull/143) is a **read-only candidate probe**, not protection or dispatch. Classic push restrictions cannot simply be assumed available for personal account ownership | Owner UI/admin inspection; evaluate **two separate** exact-ref rulesets (App-only update + independent no-force/no-delete without any bypass), including effective bypass semantics. If unsatisfiable, STOP and choose another owner-approved enforceable authority |
| Actual launch gate | `managed_cursor_launch.py` explicitly sets `PILOT_ACTIVATION_ENABLED=False`; accepted [#141](https://github.com/DaniilSydorenko/.github/pull/141) adds one new-Issue path and [#142](https://github.com/DaniilSydorenko/.github/pull/142) proves a synthetic two-Issue no-overlap/replay test | Keep switch OFF until a separately reviewed connector/runtime integration proves authenticated account inventory, policy, protection, request scope and exactly one Cursor POST |
| Financial controls | 2026-10-28 owner UI review is available privately; subscription-inclusive usage vs charged costs are distinct. No verified per-run billing attribution or Cloud-Agent-specific hard cap | Refresh provider/account visibility immediately before launch; verify On-Demand setting and included-plan semantics, max models/subagent restrictions, and one-run usage if exposed; UNKNOWN is not zero cost or unlimited included quota. Issue [#120](https://github.com/DaniilSydorenko/.github/issues/120) remains owner-gated |
| Trusted task authority | One safe code path is not an authorized generic domain backlog. Private product evidence must stay private | Fresh exact issue/repo/SHA/allowed-path scope, no duplicate active writer/PR, independent domain owner approval; public central IssueOps must not ingest private Ladvero data |

**Single live pilot contract:** after all five gates are independently evidenced and the owner explicitly authorizes **one specific low-risk task**, run one agent only, stop after its terminal result, verify the actual provider run/associated PR and exact-head repository CI, and report costs/UNKNOWN. **No automatic merge, lease release, second Issue or deploy.** Unknown provider response or ambiguous lease stays BLOCKED; no blind retries. A separate security-reviewed change would be required to update the accepted launch guard to trust rulesets; `CANDIDATE` from #143 can never override its current classic-protection STOP.

### Level 3 — Sequential continuous cycle: NOT AUTHORIZED

- Preconditions: Level 2 genuinely passes in live provider traffic, owner observes one safe outcome, and the lease remains exclusive across failure/retry. Offline two-Issue [#142](https://github.com/DaniilSydorenko/.github/pull/142) is useful **synthetic test evidence**, not live validation.
- Build or adopt the **smallest** trusted event-to-existing-controller bridge *only where the current GitHub/Cursor infrastructure cannot do the transition*, with durable event idempotency, replay-protected request IDs, terminal verification and no surprise model wakeups. **Do not deploy a second scheduler/worker/controller merely for periodic polling.**
- Pre-approve an explicit, finite and low-risk Issue set **per owning domain**, with path/CI/budget limits and revocation/STOP controls. Only accepted merges with required domain-level approval may release a lease; frontend user-device acceptance and backend/security gates cannot be inferred from code-green.
- Prove **two actual sequential provider tasks**, including an intentional duplicate event and a simulated failure/recovery path; observe **zero concurrent agents, zero unauthorized merge, no scope spill, exact-head checks, traceable provider usage and durable replay prevention**.
- STOP on missing cost visibility, unprotected writer, changed SHA, unknown auth, unverified domain acceptance, more than two evidence-backed corrections, stale PR/Issue, failed check or human hold. One domain's blocker should not block an independently and explicitly authorized domain task, but must not be circumvented.

### Next execution order (overrides older experimental ordering below)

1. **Owner/provider read-only discovery:** check exact branch-ruleset controls and single App bypass options for `ai-eng-cursor-lease-v1`. Do not save or activate speculative rules; do not apply `main` protection as a substitute. Track the separate HQ `main` owner decision in [#108](https://github.com/DaniilSydorenko/.github/issues/108).
2. **Review #143 and its exact-head CI;** candidate semantics are conditional on GitHub's actual rule enforcement and app identity. Keep this PR unmerged until domain/security review. No ruleset or admin write here.
3. **Provider evidence:** refresh account-level Cloud Agent GET inventory and spending restrictions through owner-authorized channels, without exposing account data/keys in public HQ; record a sanitized verdict in existing [#120](https://github.com/DaniilSydorenko/.github/issues/120).
4. **Only after real protection:** design the smallest **disabled-by-default** live preflight/execution adapter and separate GO decision. Do not activate automatically by merging documentation/tests.
5. **One live task → verify → stop;** after explicit owner acceptance, consider Level 3 event handoff using the already-accepted code, not a second orchestration stack.

**Out-of-scope evidence:** LADVERO frontend work and its Issue/PR numbers are owned by the private LADVERO repository. Product tasks, private QA and agent-session details are not replicated in public HQ.

## 2026-10-26 blocker correction: personal GitHub owner vs exclusive App writer

**New live fact:** `DaniilSydorenko/.github` is public but its GitHub owner
type is `User`, not `Organization`. The dedicated lease branch last reported
`protected:false`, and the protection GET was inaccessible to the current
connector (`403 Resource not accessible by integration`). No rulesets were
visible. Accepted PR #133 requires a protected ref with exactly one trusted
GitHub App writer and no human/team push rights. A regular personal-repo
branch protection rule is **not equivalent** to that exclusivity.

GitHub explicitly documents `Restrict who can push to matching branches` for
organization-owned repositories, not personal repositories:
https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/managing-a-branch-protection-rule

**Therefore:** DO NOT instruct the owner merely to turn on a personal branch
protection rule and expect the current exact-app-writer gate to pass. GitHub HQ
owns an [explicit decision #108](https://github.com/DaniilSydorenko/.github/issues/108):
select a minimally invasive truly exclusive lease-writer authority, possibly
an organization-owned repository with app-only push restrictions, or another
equally enforceable CAS mechanism. Do not create/migrate any resource without
owner approval. Keep Cursor launch and unattended chaining disabled until
negative bypass and positive atomic-CAS tests prove real enforcement.

## 2026-10-26 accepted implementation and activation reality

The owner-requested closeout independently verified these squash merges on public HQ `main`:

- [#133](https://github.com/DaniilSydorenko/.github/pull/133), merge `1423ec59`: fail-closed live lease-ref protection audit before any managed Cursor POST. This does NOT configure effective GitHub protection.
- [#134](https://github.com/DaniilSydorenko/.github/pull/134), merge `7c2e3305`: bounded one-step next-Issue preview, stable request ID and existing-PR-first classification. This does NOT grant next-Issue launch.
- [#135](https://github.com/DaniilSydorenko/.github/pull/135), merge `435675d4`: pure terminal-run/PR verification, exact-head CI/Secret Scan checks, bounded correction proposals, owner/deploy/device gates. This does NOT make a model call or free the lease.

**Still blocked:** Last live GitHub read showed `ai-eng-cursor-lease-v1` `protected:false`. The accepted managed launch still contains `PILOT_ACTIVATION_ENABLED = False`. No authenticated continuous runtime, trusted private-domain event-to-execution adapter, effective exclusive writer, verified per-run billing or owner standing authorization exists. The public HQ repository must never store private domain Issue/PR/branch/SHA evidence.

**Next valid order:** protected lease + exclusive writer; account-scoped provider GET and billing safety; one separately approved bounded real Cursor pilot; independent terminal/exact-head checks and owner acceptance; durable release/recovery; only then a separately authorized one-at-a-time chain. [Owner gate #120](https://github.com/DaniilSydorenko/.github/issues/120) stays OPEN.


## Mission and target experience

Eliminate human copy/paste as the transport between ChatGPT, GitHub and Cursor, then enable **bounded, evidence-driven agent execution** at an acceptable cost and with minimal owner attention.

Desired path: **owner goal → domain-owned roadmap reconciled against accepted branch and existing PR/Issues → explicit eligible Issue/PR → one authorized Cursor writer → exact-head checks and bounded review/correction → owner/domain-controlled integration → evidence-backed roadmap acceptance**. A blocked PR in one domain must not stall independent eligible work in another.

This ChatGPT conversation is a *human decision interface*, **not** a continuously running background controller. An agent may continue within its supported Cursor session or automation only when a separate execution contract and platform mechanism explicitly authorize it. GitHub is the transport and source of engineering evidence; it does not transfer ChatGPT memory, connector access or execution authority to the agent.

**Optimization objective:** accepted useful results per unit of **money + owner attention + elapsed time**, with safety and regression constraints always binding. Do not optimize commits, PR count, token count or roadmap percentages as outputs.

## Progress vocabulary

- **VERIFIED:** a documented acceptance experiment exists, tied to live GitHub/CI/provider evidence, *for the specific capability claimed*.
- **PARTIAL:** some steps proven, essential exit checks pending.
- **NOT STARTED:** concept only; no tested implementation.
- **BLOCKED:** exact missing permission, environment or decision with evidence.
- **N/A:** capability not needed unless a verified gap emerges.

Statuses below describe the *AI Engineering initiative*, not any domain product's mutable task percentage or GitHub HQ's milestone score. **No synthetic phase percentage.** Each gate is independently accepted or open. Never copy mutable product roadmap data here.

## Current verified baseline (2026-10-22)

**2026-10-24 Low-Burn rollout accepted (documentation, not measured economy):** central [Issue template/rules #113](https://github.com/DaniilSydorenko/.github/pull/113), HQ [agent entry #114](https://github.com/DaniilSydorenko/.github/pull/114) and all six domain `AGENTS.md` PRs [Control Plane #179](https://github.com/DaniilSydorenko/autopilot-control-plane/pull/179), [LADVERO #245](https://github.com/DaniilSydorenko/listing-kit/pull/245), [Career #181](https://github.com/DaniilSydorenko/career-intelligence/pull/181), [Handbook #130](https://github.com/DaniilSydorenko/engineering-handbook/pull/130), [Labs #66](https://github.com/DaniilSydorenko/engineering-labs/pull/66), [Haversine #192](https://github.com/DaniilSydorenko/haversine-geolocation/pull/192) were confirmed merged and their entrypoints read from default branches. **This is 7/7 instruction availability, NOT automated consumption, token limits or verified savings.** [Provider-usage acceptance #120](https://github.com/DaniilSydorenko/.github/issues/120) is OWNER-GATED; no new Cursor executions just to collect metrics. Offline [Decision Gate #112](https://github.com/DaniilSydorenko/.github/pull/112) is accepted `main` research, not live provenance, an automatic agent router or permission to merge.

- **Pilot 01:** [Haversine issue #173](https://github.com/DaniilSydorenko/haversine-geolocation/issues/173). ChatGPT used GitHub to dispatch a strictly read-only task through `@cursor`. Cursor Cloud launched, read the scoped files, and its normal `cursor[bot]` comment carried the answer back to GitHub; ChatGPT re-read and checked the facts. A direct agent-side `addComment` call failed, so **agent-native write via that tool is NOT VERIFIED**. The standard Cursor completion update worked. Issue closed.
- **Pilot 02:** [task #174](https://github.com/DaniilSydorenko/haversine-geolocation/issues/174) → [Cursor-authored PR #175](https://github.com/DaniilSydorenko/haversine-geolocation/pull/175). A real V2 pole-distance regression was reproduced and fixed in two scoped files, with regression tests, owner-reviewed diff and **10/10 applicable exact-PR-head CI jobs** verified. Owner-authorized squash merge: [`029faec92c1821fca343595d1fefa423d21b9c62`](https://github.com/DaniilSydorenko/haversine-geolocation/commit/029faec92c1821fca343595d1fefa423d21b9c62). Roadmap sync [PR #176](https://github.com/DaniilSydorenko/haversine-geolocation/pull/176) merged at [`7ca9456b33761cda2b6e52aeef5df8ff157f6f5b`](https://github.com/DaniilSydorenko/haversine-geolocation/commit/7ca9456b33761cda2b6e52aeef5df8ff157f6f5b). **Push-triggered post-merge CI not independently retrieved with the connector and remains UNKNOWN**; PR CI must not be substituted.
- **Provider configuration observed from owner's screenshots:** GitHub App connected; Cursor Cloud available; outbound network reduced to provider defaults + user allowlist; model dropdown showed `composer-2.5-fast`. **Owner verified `On-Demand Spending: Disabled` and `Monthly Limit: Disabled` on 2026-10-22**; this means the extra on-demand charging path is currently off, not that the included subscription pool is unlimited or that individual tasks have dollar caps. Account settings may change; verify before unattended work.
- **Usage attribution:** owner Cursor Usage screenshot for Oct 21 UTC shows cloud-marked `grok-4.7-high-fast` at 22:30 (Pilot 01) and `composer-2.5-fast` at 22:49 (Pilot 02), both classified `Included`, and no `On-demand` for the selected day. This does **not** establish exact per-pilot tokens or charged USD; future on-demand behavior depends on the account setting remaining disabled. **Per-pilot cost: UNKNOWN.**
- **Pilot 03 ACCEPTED (2026-10-22):** [Issue #177](https://github.com/DaniilSydorenko/haversine-geolocation/issues/177) → [PR #178](https://github.com/DaniilSydorenko/haversine-geolocation/pull/178). Stage A produced North Pole `nearest()` test at `76ccbeaade69bce6960d1ddb8e9198708c6fac82`; ChatGPT issued exactly one owner-authorized review comment **on existing PR #178** for South Pole coverage. Cursor updated the **same PR and branch** `cursor/nearest-north-pole-regression-0b6f` and linked the **same provider Cloud session ID** `bc-e11ca7b4-d48d-4d8d-9f13-3a0f85df0b6f`, reaching exact head `45fbf48a119d1a09b6ed5a5183b95851cafd61ff`. Local focused tests (12), quality and typecheck reported PASS; independent [CI](https://github.com/DaniilSydorenko/haversine-geolocation/actions/runs/39754263327) and [Secret Scan](https://github.com/DaniilSydorenko/haversine-geolocation/actions/runs/39754263245) confirmed PASS on the exact PR HEAD. Owner-authorized squash merge [`9330b4585cc3d4ec9289c52f90730cf751a1fedc`](https://github.com/DaniilSydorenko/haversine-geolocation/commit/9330b4585cc3d4ec9289c52f90730cf751a1fedc); accepted `master` and issue closure verified. **No second PR/writer observed; this does not prove a technical branch lock. Post-merge push CI: UNKNOWN via connector. Per-run cost: UNKNOWN.** Haversine release/RC decisions are independent.
- **Next experimental gap:** Pilot 04 — **real failure → diagnosis → bounded correction → exact-head PASS or explicit STOP**. A fresh eligibility/collision preflight is mandatory before any task launch. Test branch handoff and per-run cost separately; no mass agent queue or repeated passed pilots.


## Seven-repository reassessment — what changed (2026-10-23)

Owner-directed, read-only discovery across exactly the seven repositories in [HQ registry](../../../governance/repository-registry.json) showed that **roadmap-to-Issue conversion is broadly achieved, but dispatch readiness is not**. This initiative does NOT take over domain PR triage, priorities or releases. The examples below are point-in-time **case studies and pointers**, not a shared mutable status database or a fleet dashboard. Re-read source at execution time.

| Repository | Learned constraint and current action authority |
| --- | --- |
| [GitHub HQ](https://github.com/DaniilSydorenko/.github) | HQ-specific closeout Issues [#107–109](https://github.com/DaniilSydorenko/.github/issues) exist. Owner-controlled publication [PR #82](https://github.com/DaniilSydorenko/.github/pull/82) remains separate. The initiative is **not** the HQ roadmap or fleet manager. |
| [Autopilot Control Plane](https://github.com/DaniilSydorenko/autopilot-control-plane) | Lean v3 L0–L7 is an accepted architecture. [Reported health](https://github.com/DaniilSydorenko/autopilot-control-plane/blob/main/state/latest.json) and [worker telemetry](https://github.com/DaniilSydorenko/autopilot-control-plane/tree/main/telemetry) demonstrate observation, **not accepted PR throughput**. Some historical incident references can outlive closed Issues. Never add another scheduler as a cosmetic cure. |
| [Ladvero](https://github.com/DaniilSydorenko/listing-kit) | **Fresh 2026-10-23 reconciliation:** [AI #212](https://github.com/DaniilSydorenko/listing-kit/pull/212) **MERGED** as `b514ef92`, [VI #215](https://github.com/DaniilSydorenko/listing-kit/pull/215) **MERGED** as `822e24b2`; [AI #216](https://github.com/DaniilSydorenko/listing-kit/pull/216) remains **OPEN** and overlaps six source/test/shared paths with already-merged #212, so its former independent green CI cannot prove integration on new `main`. Roadmap [draft #214](https://github.com/DaniilSydorenko/listing-kit/pull/214) and owning reconciliation [#235](https://github.com/DaniilSydorenko/listing-kit/issues/235) are still separate. Native iPhone, Gemini and full-history secret acceptance are independent owner gates. This is a time-bound example; **refresh again before a write**. |
| [Career Intelligence](https://github.com/DaniilSydorenko/career-intelligence) | PLATFORM, PUBLIC, DATA and ECOSYSTEM have distinct sources. Live production source [#131](https://github.com/DaniilSydorenko/career-intelligence/issues/131), DATA authorization [#166](https://github.com/DaniilSydorenko/career-intelligence/issues/166), website/API [#125](https://github.com/DaniilSydorenko/career-intelligence/issues/125) and hosting implementation [#174](https://github.com/DaniilSydorenko/career-intelligence/issues/174) are **not one Cursor job**. [R0–R23 index PR #173](https://github.com/DaniilSydorenko/career-intelligence/pull/173) is proposed only until owner acceptance. Never expose private source or silently promote career claims. |
| [Engineering Handbook](https://github.com/DaniilSydorenko/engineering-handbook) | Accepted [manifest](https://github.com/DaniilSydorenko/engineering-handbook/blob/main/automation/ecosystem-handbook-manifest.json) marks 30/188 topics authored, while a 188-topic draft is in a **stacked PR chain** rooted at [#64](https://github.com/DaniilSydorenko/engineering-handbook/pull/64); owner-gated [#91](https://github.com/DaniilSydorenko/engineering-handbook/pull/91) reconciles integration, [draft #84](https://github.com/DaniilSydorenko/engineering-handbook/pull/84) contains the detailed issue-linked roadmap. Do not regenerate chapters already drafted or equate a draft score with accepted main. |
| [Engineering Labs](https://github.com/DaniilSydorenko/engineering-labs) | [Master tracker #19](https://github.com/DaniilSydorenko/engineering-labs/issues/19) covers 14 milestones and 12 bounded agent contracts; [AG-01 #34](https://github.com/DaniilSydorenko/engineering-labs/issues/34) is a small read-only first exercise **if separately dispatched**. Scenario IDs remain unfrozen. Platform scaffolding may be agent-built; learner-owned BUILD/HARDEN/EVOLVE solutions must **never** be generated or marked complete by Cursor. |
| [Haversine](https://github.com/DaniilSydorenko/haversine-geolocation) | Stable **candidate 2.0.1** and exact-version manual staging capability were merged in [#190](https://github.com/DaniilSydorenko/haversine-geolocation/pull/190)/[#191](https://github.com/DaniilSydorenko/haversine-geolocation/pull/191), but canonical roadmap and [#187](https://github.com/DaniilSydorenko/haversine-geolocation/issues/187)/[#188](https://github.com/DaniilSydorenko/haversine-geolocation/issues/188) still reference 2.0.0 or pre-implementation states. **Reconcile/supersede before dispatch**; no public stable npm release proof here. |

**Accepted advisory offline research (2026-10-24):** [Decision Gate PR #112](https://github.com/DaniilSydorenko/.github/pull/112) implements offline fail-closed classification with 22 synthetic test cases and three manually sourced read-only dry-runs. Its input attestation is **not** automated GitHub evidence collection; live semantic matching, owner validation, writer leases, dispatch and issue synchronization remain unproven. The prototype is a separately reviewed experiment, not a new mandatory GRS/fleet control.

**Conclusion:** the highest-value missing capability is **delta-first eligibility and integration reasoning** over existing work, not backlog generation or more long-running workers. A domain blocked on acceptance, private data or a stacked PR does **not** globally block other eligible domains.

## Mandatory task routing contract — evaluated per authorized attempt

The following is a **decision procedure**, not a new fleet service, central queue, label mandate or GitHub HQ monitoring job. Prefer reading the owning repo's existing files and GitHub Issues/PRs instead of duplicating mutable status.

1. **Resolve authority:** identify the exact owning repository/lane and current `AGENTS.md`, domain roadmap, owner/worker permissions, security/QA/release gates. Cross-repository scope or unknown authorization means STOP / owner handoff.
2. **Refresh evidence:** read accepted default-branch SHA and target task, related Issues/PRs (including relevant changed paths, bases and proposed stacks), checks and deployed/provider evidence **only when relevant**. A task title, issue checkmark, roadmap %, mergeability and green PR CI are not sufficient alone.
3. **Classify the next action:** `ALREADY_ACCEPTED` (same accepted outcome), `SUPERSEDED` (owner-changed target with accepted replacement), `EXISTING_PR` (review/reconcile **that** PR), `READY` (independent bounded leaf with owner permission), `WAITING_DEPENDENCY`, `OWNER_GATE`, `EXTERNAL_BLOCKED`, `DEFERRED`, `UNSAFE`, or `NO_READY_WORK`. These are **ephemeral decisions**, not a second authoritative state store.
4. **Apply dependency and collision rule:** if same-file/semantic overlap, stacked base or another writer exists, choose an **integration/review action first** or stop. Do not infer lack of conflict from independent CI green, or rewrite/rebase another owner's branch. Never treat all old PRs as global cleanup prerequisites.
5. **Choose minimum-cost executor:** GitHub Connector for read-only inspection/document/issue preparation when sufficient; Cursor for a permitted implementation/verification leaf. **Issue creation alone is never a trigger.** No implicit auto-merge, owner approval, paid model upgrade, hosted data mutation or cross-domain worker activation.
6. **Close the loop:** require exact PR HEAD test/security evidence, accepted default-branch readback **after any authorized merge**, and separate deployed/registry/device/data proof wherever needed. Write the smallest useful outcome/blocked explanation into the **existing owning Issue/PR** and reconcile only its own roadmap.

**Hard stop:** unexpected HEAD, unapproved data/secret/billing exposure, failing required checks, two identical uninformative retries, unknown or changed owner scope, no remaining READY unit, or explicit human decision. Protected branch rule availability is provider/plan-dependent; prompt instructions and a same-session identifier do **not** constitute an atomic branch lease.


## Phase 1 — Foundation, permissions and spending safety — PARTIAL

1. **Transport/baseline:** GitHub App and Cursor Cloud verified for Haversine Pilots 01–03; owner/account/network constraints inspected. No permanent seven-repo write delegation.
2. **Secret and boundary safety:** least privilege, read-before-write, prompt-injection isolation and domain rules come before any pilot. Default model/quotas from current provider settings, not old screenshots.
3. **Billing guard:** last owner observation showed Cursor On-Demand Spending **Disabled** (2026-10-22); this is neither an unlimited included quota nor a per-task cost cap. Exact per-run token/charged usage remains UNKNOWN.
4. **Budget/abort evidence:** use [Budget & Measurement](BUDGET_AND_MEASUREMENT.md), keep invoices and private account identifiers out of public GitHub; stop if controls cannot be verified for unattended execution.

**Exit:** account/authority verified for the specific run, safe task contract and honest cost status. Do not re-audit the fleet for each agent.

## Phase 2 — GitHub as transport, no copy/paste — VERIFIED FOR MANUAL PILOTS

1. **Pilot 01:** read-only Issue #173 → @cursor → completion via cursor[bot] → ChatGPT verification. Agent-native GitHub comment mutation remains unverified.
2. **Pilot 02:** Issue #174 → PR #175 → tested scoped fix → explicit owner merge.
3. **Pilot 03:** Issue #177 → PR #178 → one authorized review comment → same PR/branch/session ID, exact-head green, owner merge.
4. **Non-goal:** successful synchronous transport does not mean that ChatGPT is a resident event processor or has delegated Autopilot permissions.
5. **Pending for unattended use:** duplicate-trigger/idempotency prevention under real notifications, retries and event delivery.

**Exit:** **met for owner-mediated task/review transport**; always-on automatic triggers remain OPEN. Do not repeat pilots to generate activity.

## Phase 3 — Delta-first work selection and integration preflight — PARTIAL / HIGHEST PRIORITY

1. **Roadmap coverage:** seven domain owners decomposed remaining work into local GitHub Issues/trackers; *coverage ≠ accepted implementation or READY-to-dispatch*. Read source per domain; no central copies.
2. **Accepted-vs-proposed discrimination:** distinguish accepted default branch, unmerged draft/stack, real deployed artifact and human-owner proof. Verified manually across seven repos; automation not proved.
3. **Dependency and ownership graph:** issue ↔ roadmap item ↔ existing PR/stack ↔ changed paths ↔ owner/data/release gate. Apply the mandatory classification above before running any new agent.
4. **Reconciliation-first:** already-implemented stale issues become evidence/supersession, overlapping PRs become one domain-owned integration order; do NOT launch a duplicate fix. Haversine #187/#188 and Ladvero #212/#216 are regression case studies.
5. **Independent progress:** if one domain says OWNER_GATE or WAITING, find an independently authorized READY task elsewhere, or honestly return NO_READY_WORK. Do not bypass a blocker.
6. **Observation consistency prototype — RESEARCH ONLY (PR #112, 2026-10-23):** offline `evidence_reconcile.py` and 15 additional synthetic checks confirm stale Issue/default-SHA/PR-head and unproven-acceptance cases fail to `NEEDS_EVIDENCE`. A one-time Ladvero #217/#216 stale-vs-fresh metadata exercise returned `NEEDS_EVIDENCE` / `launched:false`. This is **not** trusted automated live evidence capture, semantic matching, owner authorization, technical locking or accepted PR integration; milestone remains PARTIAL.

**Exit:** replay a **bounded set of real repo cases** including stale Issue, same-file overlap, stacked PR, production permission gate, learner-only work and genuinely READY task; each selects the safe action with no duplicate Cursor launch. Record actual outcomes, not guessed scheduling capability.

## Phase 4 — One writer, PR integration and safe device handoff — PARTIAL

1. **PR/session binding:** Pilot 03 verified a same-PR/same-branch/same-provider-session follow-up; identity alone does not prove mutual exclusion.
2. **Integration plan:** for overlapping AI code or Handbook stacks, review base and actual changed paths, determine authorized merge order, recompute exact-head checks after prior integration and perform fresh main readback. Green independent CI ≠ integrated result.
3. **One active writer:** human procedure verified in pilots; **technical branch/PR lease NOT VERIFIED**. Explore minimal GitHub/Cursor-native ownership signaling or tested conditional SHA gate before considering external locks; fail closed on ambiguous ownership.
4. **MacBook ↔ phone/cloud:** push state, release writer role, re-read branch/HEAD on destination and resume the same PR only if safe. Never run desktop and Cloud writers simultaneously.
5. **Authority:** domain owner decides reviews/merges and release; the initiative cannot merge arbitrary app stacks on HQ authority.

**Exit:** two nontrivial sequential integration/handoff cases with no duplicate writer, exact heads and bounded owner decisions; technical anti-race enforcement must be tested or explicitly recorded as unsupported/manual-only.

## Phase 5 — Bounded engineering loop and self-correction — PARTIAL

1. **Already shown:** plan → scoped fix/tests → PR → exact-head CI → owner review and revision (Pilots 02/03).
2. **Pilot 04 — NEXT engineering test:** one legitimate deterministic failing test/CI or a controlled failure **on an isolated task branch**, diagnose from actual evidence, apply up to two distinct bounded corrections, rerun checks and stop at reviewed PR; never intentionally break main or weaken required checks.
3. **No endless recovery:** repeat equivalent failure twice without new evidence → BLOCKED with fingerprint; unknown environment or external permission → STOP, not speculative workaround.
4. **Precise done:** code merge, deployed acceptance, npm distribution, real iPhone Safari, private Wave 2 and learner practice are **separate** facts. No pass-by-documentation.
5. **Policies:** no agent-generated learner solutions, private import or publication, auto-releases, unrestricted subagents, source mutation across owners or self-approval.

**Exit:** an observed FAIL → diagnosis → safe correction → exact-head PASS, or evidence-based BLOCKED, including attempt count and no authority expansion.

## Phase 6 — Fresh context, evidence and unit economics — PARTIAL

1. **Context preflight:** reconstruct only the task-relevant canonical docs, accepted SHA, live related PRs and owner constraints. Do not carry old chat assumptions or rescan all seven for every action.
2. **Evidence trace:** Issue → provider session → PR base/head → checks/review → accepted merge SHA → optional deployed/corpus/device/registry proof. Missing proof = UNKNOWN, not PASS.
3. **Cost measurement:** attribute model, tokens and actual charged vs included usage per run (if provider exposes it), owner interventions, elapsed time, accepted results and failed/repeated attempts. Pilot 01–03 dollar attribution remains UNKNOWN.
4. **Comparison:** compare equivalent small task types with/without agent, fresh vs continued session and correction effort. Do not confuse a GREEN scheduler or 100 generated Issues with productive accepted delivery.
5. **Data minimization:** no new cost/status database; private usage data remains in owner-controlled provider/account location, with safe summaries in existing Issues.

**Exit:** ≥3 comparable tasks with reproducible outcome + effort/cost evidence; if billing unavailable, honestly label UNKNOWN and do not claim cost savings or autonomous spending safety.

## Phase 7 — Cross-project execution proof, not mass dispatch — PARTIAL DISCOVERY

1. **Read-only foundation:** the seven-repo roadmap-to-Issue reconnaissance is done, but this **does not** count as proven independent Cursor execution in seven domains.
2. **Labs** is a clean bounded candidate: [AG-01 #34](https://github.com/DaniilSydorenko/engineering-labs/issues/34) read-only first, only after explicit owner launch; no learner-task solution or premature Scenario IDs.
3. **Ladvero** is an integration candidate **after** its active AI/VI/roadmap PR owners reconcile and authorize a nonoverlapping leaf. Do not send #217–219 into active same-file writers.
4. **Career Intelligence** can test synthetic-only, provenance-safe or docs-only leaves; no private workbook, production DB write, real employer claims, host publication or cross-owner approval.
5. **Handbook** demonstrates safe stack/integration routing; do not regenerate drafted chapters or count a draft as 188 accepted chapters. Haversine remains the numeric/compatibility control.
6. **External evaluator:** keep repository-specific CI, public-safe synthetic fixtures and owner human checks. Prefer one small pilot per distinct project type, not concurrent agent swarms.

**Exit:** at least two independent project types yield accepted useful results and correct WAITING/OWNER_GATE/NO_READY_WORK behavior, with zero duplicated work or security scope crossings. No fleet-autonomy claim from planning coverage alone.

## Phase 8 — Minimal orchestration and Harness² experiments (both OPTIONAL) — NOT STARTED

**Orchestration path — CONDITIONAL:** only after repeated evidence that GitHub/Cursor-native Issue/PR events and provider session continuation cannot safely implement the necessary READY-task transitions. Try native subscriptions/manual owner triggers first. A smallest adapter/dispatcher may be proposed **only** with: owner approval, actual event dedupe, target/branch lease, per-task opt-in, spend guard, retry/stop state, audit/rollback and explicit non-interference with the existing Autopilot scheduler. Do not assume this ChatGPT thread is an always-on worker.

**Harness² path — INDEPENDENT OPTIONAL RESEARCH:** isolated benchmark of prompts, skills, hooks, executors, context selection and model routing on safe synthetic/unseen tasks. Promote only replicated improvements in correctness, cost and owner attention; no automatic policy, security or billing modification. No new repositories or services until an independent, measured use case justifies them.

**Exit:** **N/A** is an acceptable result if native tools are sufficient. Otherwise a separate owner-approved smallest demonstrably necessary component, not a new default architecture.

## Phase 9 — Engineering Control Plane product hypothesis (OPTIONAL) — NOT STARTED

1. **Decision, not precondition:** consider a distinct ECP product only after repeated cross-project integration/permission/visibility friction cannot be solved within current provider/GitHub/domain ownership.
2. **Possible capabilities:** an owner-facing view of eligible vs blocked work, explicit executor/branch leases, reproducible context provenance, cost-aware routing, and permission decisions **only where actually supported**.
3. **Do not duplicate:** no competing Control Plane, domain roadmap database, worker telemetry store, fleet scheduler, governance engine or status dashboard solely for a nicer interface.
4. **Product gate:** assess alternatives, portability, access control, prompt-injection and private-data risk, reliability, demand and unit economics. Require owner GO and a narrow demonstrable MVP if ever warranted.
5. **Stopping criterion:** if original GitHub/Cursor workflow meets the goal safely and economically, do not build ECP.

**Exit:** independently justified owner product decision, not an automatic Phase 8 deliverable.

## Next ordered experiments and decision gates (not standing automations)

> **2026-10-28 precedence:** the activation-critical path above supersedes this older research-pilot ordering for operational decisions. The historical list below remains for provenance, not authority to dispatch.

1. **First: task-readiness pilot** — classify existing same-file, stacked, stale-version and owner-gated cases from the above seven-repo examples; publish only links to owning issues/PRs, no new tracking database. Validate that selection rejects duplicate work.
2. **Pilot 04 self-correction** — once an owner authorizes a bounded relevant failure task, prove finite repair/STOP with exact-head checks and no unsafe retries.
3. **Pilot 05 independent second domain** — consider Labs #34 for read-only baseline and later a bounded implementation leaf; or a non-overlapping Ladvero fix only after its integration gate. **No mass Cursor launches.**
4. **Single-writer / device handoff** — verify desktop↔cloud transition; do not call GitHub PR binding an atomic lease.
5. **Per-task usage evaluation** — actual provider attribution if possible; only then evaluate an optional dispatcher or Harness experiment.

**All are conditional on owning-domain permission and a fresh per-task preflight; none authorizes a release, merge, deployed service, scheduler, billing change or new worker.**

## Original nine-phase approach — changes in v2

- **Retain:** nine phases, direct ChatGPT ↔ GitHub ↔ Cursor flow, owner approval gates, exact-head CI, Low-Burn and minimal infra.
- **Promote:** roadmap-to-Issue reconciliation, **delta-first eligibility**, PR integration/stack sequencing and dependency ownership to mandatory early gates (Phases 3–4).
- **Separate:** green telemetry, green individual PR CI, accepted default-branch integration and actual deployed/public/learning acceptance.
- **Reorder:** cross-project proof **before** optional orchestration/Harness work; build no dispatcher merely because Issues now exist.
- **Defer/remove from required path:** always-on scheduler, custom queue/DB, universal GitHub policy, automatic merge fleet, model router, full ECP product, repeated audits of all seven repos.
- **Record as unverified:** Pilot 04 self-correction, technical branch lease, Mac↔cloud handoff, per-run cost, unattended dedupe and safe automatic next-Issue selection.

## Independent boundaries — no reorganization of existing systems

- [GitHub HQ roadmap](../../../reports/github-hq/ROADMAP-LIVE.md) owns GitHub **infrastructure only**; this initiative is **not** an HQ milestone and does not reopen frozen Governance v1 or issue #56 Option B.
- [HQ/autopilot boundary](../../../reports/github-hq/HQ-AUTOPILOT-BOUNDARIES.md) forbids HQ domain PR management. Initiative experiments require the **relevant domain owner's permission**; a ChatGPT-to-Cursor task is not universal write authority.
- [Autopilot Control Plane](https://github.com/DaniilSydorenko/autopilot-control-plane/blob/main/CONTROL_PLANE.md) owns scheduled fleet governance and telemetry; this initiative neither joins its fleet nor changes its scheduler, policy, reporting or approval.
- Domain roadmaps, AGENTS.md, CI, package/release state, publication and owner gates remain authoritative; this document never overwrites them.
- Public-safe descriptions only; no private customer/work data, credentials, billing exports or raw usage/account identifiers in this public repository.

**Change discipline:** Update this initiative file only on a meaningful acceptance or owner decision, in a small reviewed PR. This v2 revision is a strategy proposal until accepted on HQ main; it cannot update any domain roadmap. No hourly polling, PR-count reports, percentage churn or self-generating governance tasks.

## 2026-12-05 — Independent stabilization audit and integration plan

Claude Code reported F1–F12 (four P0, eight P1); see PRs #265 and #266. These are proposed fixes, not live acceptance evidence. #264 failed on test syntax; coordinating engineer corrected it in 7c5ee074, CI pending. #239 remains PENDING; authorization expires 2026-12-06T00:50:47Z. Do not mutate queue or replay history to unblock it.

Integration order: review and green #264, review #265 and verify combined main CI, then manually tick the existing authorized queue. Review #266 separately before production acceptance; in particular prove recovery history, singleton ownership, original bound exact-head evidence during post-merge reconciliation, and bounded time/retry behavior. No additional paid launches outside authorization. Haversine 3/3 and five-task LADVERO live acceptance remain mandatory; UI deferred.

Audit limitations: original provider/ref failure not proven; provider scans grow with unarchived agents; ambiguous DISPATCHING without agent remains fail-closed; startingRef omission can HOLD; cron cadence not proven; pending-CI wait lacks dedicated test. Combined offline incident replay reported passing by Claude, not independently reproduced by coordinator. #265 adds GET-only retry, diagnostics and final authorization check. #266 adds crash recovery and structured summaries. Neither is yet integrated at this checkpoint.

### Integration checkpoint

#264 merged at `2636b01c9a2f41bbf064db23fe92f77cbbc80727` after corrected offline CI. #265 merged at `f38603bd0951e32e689896e3046162b7b4864113` after green PR CI; combined main source verified to retain replay proof, final authorization gate and diagnostics. Combined main CI and live acceptance remain pending. Queue revision 7 unchanged, #237/#238 DONE, #239 PENDING. #266 remains under independent security review.

## Final stabilization integration — 2026-12-05

#266 merged at `5bcdc79909074b5513ea5970530a5a30df873891`, reviewed head `3cfeea9b2d3d4ab66af7db9e5ba0773fcfc2b003`; three PR workflows green. Author reports 873 tests, one skipped, and shadow replay of #239 with simulated POST/merge. Coordinator inspected replay and head pinning changes; no full independent security sign-off. Scan deadline 360 seconds is cooperative, not a hard wall-clock guarantee. Original #239 stop cause unknown. Lease IDLE r62, queue r7, 2/3 DONE before merge. Next: owner manual bounded tick within existing expiry, verify live #239, then separately authorize Batch B (#243–245); Batch C (#246–248) reserve only. No new paid authorization or protected state mutation. Live acceptance pending. Expiry handling for in-flight work and final summary omission remain follow-up items.

## Live acceptance Batch A — PASS (2026-12-05)

Run `47556209956` on engine `5bcdc79909074b5513ea5970530a5a30df873891` completed #239 in 668 seconds. Protected queue `haversine-acceptance-001` r11 records all three tasks DONE; lease IDLE r72 (`b5b5cace0c4fc9279ec94aed2f56cb03094dac5e`). PR Haversine #249 merged by `daniil-ai-eng-merge[bot]`, exact head `45fababeb241695caa667f4ceafe916e273de640`, merge `4685dd147cb22f1a11654150dde7033819485537`; Gitleaks and Test and build independently confirmed green. Final structured event: queue_complete, zero remaining launches, task_delivered true. Batch A accepted across engine versions; not proof of a fresh three-task run on the final engine. Batch B #243–245 open, requires new owner authorization (expected queue revision 11, max 3 launches, zero repairs, 24h). Batch C #246–248 reserve only. No further stabilization changes unless a reproduced release blocker. Scheduled cadence and private LADVERO acceptance remain unproven.

## Batch B — live sequential handoff checkpoint (2026-12-05)

Owner submission run `47567551485` succeeded. Queue `haversine-acceptance-002` r17: #243 DONE (PR #250, exact head `b1129ee0b2a97cd11d9a803178591f49424e006a`, merge `207a96560a1f39fea2e3abc2bf733967a4cec136`, both required checks green, dedicated merge App); #244 RUNNING (PR #251 open); #245 PENDING. Tick `47567787377` on `428af9e27325908ce610b810b511c4fa01a32edd` completed successfully in 1160.834 seconds of engine time, delivered #243 and automatically dispatched #244 within the same tick. Lease RUNNING r87; one launch remains. Continue via bounded batch tick, not new authorization or direct agent launch. Scheduled smoke evidence run `47559101162` failed with MISSING/STALE; autonomous scheduled cadence remains unproven. Batch B not yet accepted. Next milestone: #232 private control plane preparation without changing live executor or lease; single global executor migration only after acceptance and owner provisioning. Batch C remains optional.
