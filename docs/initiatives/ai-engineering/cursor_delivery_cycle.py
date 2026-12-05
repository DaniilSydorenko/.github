#!/usr/bin/env python3
"""One bounded step of the managed Cursor delivery cycle, chosen by lease phase.

    IDLE        -> trusted bundle + permit -> managed launch (activation gated)
    DISPATCHING -> read deterministic agent id: RUNNING, or BLOCKED if absent
    RUNNING     -> bounded GET-only observation; terminal -> VERIFYING
    VERIFYING   -> discover + verify PR, bind it; then exact-head acceptance;
                   owner-merged verified head -> release_verified (lease IDLE)
    BLOCKED     -> owner decision only (reject action)

Each protected workflow run performs ONE step and exits. Nothing here POSTs to
Cursor except managed_cursor_launch (gated by PILOT_ACTIVATION_ENABLED), and
nothing merges: an eligible PR is handed to the owner. Uncertain provider state
always keeps the lease; no step ever launches a replacement agent.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from http.client import HTTPException
from typing import Any, Callable, Mapping

from cursor_acceptance import ELIGIBLE, evaluate
from cursor_bundle_builder import build_launch_bundle, open_pull_requests
from cursor_execution_observer import (
    github_actions_run_id, observe_once, observe_run, provider_quiescent, reconcile_dispatching,
)
from cursor_pr_binding import PR_URL, SHA, discover_and_verify
from cursor_protected_dispatch import (
    APPROVED_OPERATION, LEASE_REF, LEASE_REPO, OWNER_ATTESTATIONS, ProtectedCursorContext,
    attestations_from_env, live_lease_state, owner_workflow_env_ok,
    protected_context_from_env, run_gates_only, task_for_context,
)
from cursor_readonly import CursorReadError, global_run_preflight, token_usage_readonly
import cursor_queue
import cursor_integration_exec
import cursor_integration_policy as integration_policy
import cursor_queue_ops
import cursor_run_report
import cursor_task_prep
import owner_authorization
from cursor_tasks import OWNER, TASKS, CursorTask, activate, registry, task_for, task_for_issue_number
from github_ref_lease import Controller, GitHubRefStore, LeaseError, fingerprint
from sequential_handoff import request_id_for_issue
from trusted_github_evidence import GitHubHTTPError

REJECT_OPERATION = "cursor-lease-reject"
# Owner-free diagnostics job (ai-eng-cursor-api-probe.yml). Distinct operation:
# protected_context_from_env() rejects it, so it can never drive a privileged step.
READONLY_OPERATION = "cursor-readonly-preflight"
# Permit items only the privileged environment's owner attestations can satisfy.
# The read-only job cannot see those variables, so it reports them separately.
ATTESTATION_GATED = frozenset(OWNER_ATTESTATIONS) | {"verified_account_scope",
                                                     "cursor_inventory_clear"}
# One owner-approved privileged run may chain lifecycle steps up to this bound.
MAX_STEPS_PER_RUN = 10


def _out(step: str, outcome: str, **fields: Any) -> dict[str, Any]:
    return {"step": step, "outcome": outcome, "automatic_merge": False, **fields}


def _with_fields(**extra: Any) -> Callable[..., dict[str, Any]]:
    def out(step: str, outcome: str, **fields: Any) -> dict[str, Any]:
        return _out(step, outcome, **extra, **fields)
    return out


def _task_from_lease(state: Mapping[str, Any]) -> CursorTask | None:
    source = state.get("source_issue_url") or ""
    parts = source.split("/")
    if len(parts) == 7 and parts[5] == "issues" and parts[6].isdigit():
        return task_for(f"{parts[3]}/{parts[4]}", int(parts[6]))
    return None


def _repo_matches(url: Any, repository: str) -> bool:
    """Provider repo URL, with or without scheme or .git (RunGit omits the scheme)."""
    if not isinstance(url, str):
        return False
    u = url.strip().lower().removeprefix("https://").removeprefix("http://")
    return u.removesuffix("/").removesuffix(".git") == "github.com/" + repository.lower()


def _starting_sha(cursor_api: Any, gh: Any, agent_id: str,
                  task: CursorTask) -> tuple[str | None, str, str]:
    """Return (sha, source, provider_echo) for the PR ancestry check.

    Preferred: the startingRef we sent, read back from the deterministic agent.
    The public API does not document echoing it back, so when it is absent or
    not a full SHA, use the task default-branch head read from GitHub. Requiring
    the PR head to descend from the CURRENT default head (behind_by == 0) is
    never weaker: a moved default branch makes the check fail closed.
    """
    echo = "agent_unreadable"
    try:
        agent = cursor_api.get_json(f"/v1/agents/{agent_id}")
        repos = agent.get("repos") if isinstance(agent, dict) else None
        refs = [r.get("startingRef") for r in repos or []
                if isinstance(r, dict) and _repo_matches(r.get("url"), task.repository)]
        ref = refs[0] if len(refs) == 1 else None
        if isinstance(ref, str) and SHA.fullmatch(ref):
            return ref, "provider_echo", "sha"
        echo = ("repo_not_reported" if not refs else "ambiguous_repo" if len(refs) > 1
                else "absent" if ref is None else "not_a_full_sha")
    except Exception:  # noqa: BLE001 - any provider failure => use GitHub
        pass
    try:
        ref = gh.get_json(f"/repos/{task.repository}/git/ref/heads/{task.default_branch}")
        sha = ((ref or {}).get("object") or {}).get("sha")
    except Exception:  # noqa: BLE001 - unknown => HOLD
        return None, "unavailable", echo
    if isinstance(sha, str) and SHA.fullmatch(sha):
        return sha, "github_default_branch_head", echo
    return None, "unavailable", echo


def _bound_pr_base_sha(gh: Any, task: CursorTask, pr_url: Any) -> str | None:
    match = PR_URL.fullmatch(pr_url) if isinstance(pr_url, str) else None
    if not match or match.group(1) != task.repository:
        return None
    try:
        pr = gh.get_json(f"/repos/{task.repository}/pulls/{int(match.group(2))}")
    except Exception:  # noqa: BLE001 - unknown => HOLD
        return None
    sha = ((pr or {}).get("base") or {}).get("sha") if isinstance(pr, dict) else None
    return sha if isinstance(sha, str) and SHA.fullmatch(sha) else None


def integration_report(doc: Mapping[str, Any] | None, task: CursorTask, gh: Any,
                       verdict: Mapping[str, Any], bound_head_sha: str) -> dict[str, Any]:
    """Report-only #231 decision: never merges; ``may_merge`` stays False while inert."""
    if doc is None:
        return {"decision": "OWNER_REQUIRED", "reasons": ["no_queue_policy"], "may_merge": False}
    try:
        protected = bool(cursor_queue_ops.required_checks(gh, task.repository, task.default_branch))
    except Exception:  # noqa: BLE001 - unreadable protection => unverified => STOP
        protected = False
    return integration_policy.integration_decision(
        policy=doc["spec"]["policy"], control_state=doc["control"]["state"],
        expired=cursor_queue_ops.authorization_gate(doc) == "queue_authorization_expired",
        verdict=verdict, allowed_paths=list(task.allowed_paths),
        bound_head_sha=bound_head_sha, branch_protection_verified=protected)


def repair_report(doc: Mapping[str, Any] | None, task: CursorTask, state: Mapping[str, Any],
                  verdict: Mapping[str, Any]) -> dict[str, Any]:
    """Report-only bounded repair accounting (#231): a decision, never a launch.

    ``repairs_used`` comes only from recorded queue progress evidence (absent = 0, since
    only a recorded repair launch can raise it); no queue policy => STOP.
    """
    if doc is None:
        return {"decision": "STOP", "reason": "no_queue_policy"}
    evidence = (doc.get("progress") or {}).get(str(task.issue), {}).get("evidence") or {}
    return integration_policy.repair_decision(
        policy=doc["spec"]["policy"], control_state=doc["control"]["state"],
        expired=cursor_queue_ops.authorization_gate(doc) == "queue_authorization_expired",
        failure=str(verdict.get("reason")), repairs_used=evidence.get("repairs_used", 0),
        provider_state_clear=state.get("phase") == "VERIFYING")


def _merge_transport(gh: Any) -> Any:
    """Write transport only with an explicit target credential; None keeps everything report-only."""
    token = os.environ.get("AI_ENG_TARGET_MERGE_TOKEN")
    return cursor_integration_exec.GitHubMergeTransport(token, gh) if token else None


def _trusted_merger(queue_doc: Mapping[str, Any] | None) -> str | None:
    """Login of the policy merge credential, only for a queue whose policy is low_risk_auto.

    Used to reconcile a merge that already happened (crash before verification/release); any
    other non-owner merger stays untrusted. No queue policy or owner_only => None.
    """
    actor = os.environ.get("AI_ENG_TARGET_MERGE_ACTOR")
    policy = ((queue_doc or {}).get("spec") or {}).get("policy") or {}
    return actor if actor and policy.get("integration") == "low_risk_auto" else None


def _tracked(queue_doc: Mapping[str, Any] | None, task: CursorTask) -> Mapping[str, Any] | None:
    """Progress entry of the leased task in the owner queue, if the queue tracks it."""
    return ((queue_doc or {}).get("progress") or {}).get(str(task.issue))


def step_verifying(*, controller: Controller, state: Mapping[str, Any], task: CursorTask,
                   gh: Any, cursor_api: Any, queue_doc: Mapping[str, Any] | None = None,
                   merge_transport: Any = None, ci_polls: int = 1, interval_s: float = 30.0,
                   sleep: Callable[[float], None] | None = None) -> dict[str, Any]:
    rid, agent_id = state["request_id"], state.get("agent_id")
    source, pr_url = state.get("source_issue_url"), state.get("pr_url")
    if cursor_api is None:
        return _out("verify", "HOLD", reason="cursor_api_unavailable")
    starting, source_kind, echo = _starting_sha(cursor_api, gh, agent_id, task)
    if pr_url != source and source_kind != "provider_echo":
        # Already bound: ancestry was proven at bind time against the then
        # default head. A squash merge moves the default head to a commit the
        # PR head never descends from, so re-check against the bound PR's own
        # base SHA as GitHub records it. Still fails closed if unreadable.
        starting, source_kind = _bound_pr_base_sha(gh, task, pr_url), "github_bound_pr_base"
    if starting is None:
        return _out("verify", "HOLD", reason="starting_sha_unverifiable",
                    provider_starting_ref=echo)
    out = _with_fields(starting_sha=starting, starting_sha_source=source_kind,
                        provider_starting_ref=echo)
    if pr_url == source:
        obs = observe_once(cursor_api, agent_id, state.get("run_id"), now=0)
        branches = obs.get("branches", [])
    else:
        branches = [{"repoUrl": "github.com/" + task.repository, "prUrl": pr_url}]
    found = discover_and_verify(gh, task, provider_branches=branches, starting_sha=starting,
                                allow_merged=pr_url != source)
    if found["decision"] == "NO_PR":
        return out("verify", "OWNER_ACTION", reason="no_pr_produced",
                    owner_action="reject with pr_url = " + str(source))
    if found["decision"] == "REJECTED":
        return out("verify", "OWNER_ACTION", reason=found["reason"],
                    owner_action="reject with pr_url = " + str(pr_url))
    if found["decision"] != "BIND":
        return out("verify", "HOLD", reason=found["reason"], detail=found)
    entry = _tracked(queue_doc, task)
    unpinned = None  # why the engine itself may not accept or merge this head
    if entry is not None:
        if entry["state"] != "RUNNING":
            return out("verify", "HOLD", reason="queue_progress_not_running")
        pin = entry["evidence"]
        if "bound_head" not in pin:
            if pr_url == source:  # first verification: persist BEFORE binding the lease
                cursor_queue.record_running_facts(
                    controller.store, task.issue,
                    {"bound_pr": found["pr_number"], "bound_head": found["head_sha"]},
                    expected_spec_digest=queue_doc["spec_digest"])
            else:
                unpinned = "bound_head_evidence_missing"
        elif (pin.get("bound_pr"), pin["bound_head"]) != (found["pr_number"], found["head_sha"]):
            unpinned = "pr_head_moved_after_binding"
    if pr_url == source:
        controller.bind_generated_pr(rid, expected_issue_url=source,
                                     generated_pr_url=found["pr_url"])
    # Without the pinned head only the owner's own merge is a decision about this head.
    merger = None if unpinned else _trusted_merger(queue_doc)
    verdict = evaluate(gh, task, pr_number=found["pr_number"], bound_head_sha=found["head_sha"],
                       trusted_merger=merger)
    # CI usually finishes minutes after the agent; waiting here avoids idling until
    # the next (often hours late) scheduled tick. Bounded; the head stays pinned.
    for _ in range(ci_polls - 1):
        if verdict["status"] != "PENDING_CI":
            break
        (sleep or time.sleep)(interval_s)
        verdict = evaluate(gh, task, pr_number=found["pr_number"],
                           bound_head_sha=found["head_sha"], trusted_merger=merger)
    if unpinned and verdict["status"] != "INTEGRATED":
        return out("verify", "OWNER_ACTION", pr=found["pr_url"], acceptance=verdict,
                    reason=unpinned,
                    owner_action="review the current head and merge it yourself, "
                                 "or close the PR and run reject")
    merge_evidence: dict[str, Any] = {}
    report: dict[str, Any] | None = None
    if verdict["status"] == ELIGIBLE:
        report = integration_report(queue_doc, task, gh, verdict, found["head_sha"])
        # Live exact-head merge only when the policy is activated (may_merge) and a write
        # transport exists. The merge is re-read from GitHub; success flows into the SAME
        # INTEGRATED release below, so no new release proof is introduced.
        if report.get("may_merge") is True and merge_transport is not None and merger:
            merged = cursor_integration_exec.merge_exact_head(
                merge_transport, repository=task.repository, pr_number=found["pr_number"],
                head_sha=found["head_sha"], decision=report, allowed_paths=list(task.allowed_paths))
            if merged.get("reason") == cursor_integration_exec.OUTCOME_UNKNOWN:
                return out("verify", "HOLD", pr=found["pr_url"], acceptance=verdict, merge=merged,
                            reason=merged["reason"])
            if merged.get("merged") is not True:
                return out("verify", "OWNER_ACTION", pr=found["pr_url"], acceptance=verdict,
                            integration_report=report, merge=merged, reason=merged.get("reason"),
                            owner_action="merge was refused; review the PR, then run advance")
            after = evaluate(gh, task, pr_number=found["pr_number"],
                             bound_head_sha=found["head_sha"], trusted_merger=merger)
            if after["status"] != "INTEGRATED" or after.get("merge_sha") != merged.get("merge_sha"):
                return out("verify", "OWNER_ACTION", pr=found["pr_url"], acceptance=after,
                            merge=merged, reason="merge_not_verified",
                            owner_action="verify the merge manually; the lease is kept")
            verdict, merge_evidence = after, {"merge": merged}
    if verdict["status"] == "INTEGRATED":
        if entry is not None:  # what was accepted must survive an interrupted release
            cursor_queue.record_running_facts(
                controller.store, task.issue,
                {"verified_head": verdict["exact_head"], "verified_merge_sha": verdict["merge_sha"]},
                expected_spec_digest=queue_doc["spec_digest"])
        controller.release_verified(rid, provider_terminal=True, integration_accepted=True,
                                    manual_approval=True)
        return out("verify", "RELEASED", pr=found["pr_url"], acceptance=verdict, **merge_evidence,
                    next_task="select via sequential_handoff (previous_pr input)")
    if verdict["status"] == ELIGIBLE:
        return out("verify", "INTEGRATION_READY", pr=found["pr_url"], acceptance=verdict,
                    integration_report=report,
                    owner_action="review and merge the exact head; then run advance")
    if verdict["status"] == "REJECTED":
        return out("verify", "OWNER_ACTION", pr=found["pr_url"], acceptance=verdict,
                    repair_report=repair_report(queue_doc, task, state, verdict),
                    owner_action="close the PR, then run reject")
    return out("verify", "HOLD", pr=found["pr_url"], acceptance=verdict)


def advance(*, store: Any, gh: Any, cursor_api: Any, ctx: Any,
            attestations: Mapping[str, bool], dispatch: Callable[..., dict[str, Any]],
            max_polls: int = 10, interval_s: float = 30.0,
            sleep: Callable[[float], None] | None = None,
            ci_polls: int = 1) -> dict[str, Any]:
    controller = Controller(store)
    snap = store.read()
    state, phase = snap.state, snap.state.get("phase")
    if phase == "IDLE":
        return _out("dispatch", "DISPATCH_ATTEMPTED", result=dispatch(snap.state))
    task = _task_from_lease(state)
    if task is None:
        return _out("observe", "OWNER_ACTION", reason="lease_not_owned_by_registered_cursor_task",
                    lease_phase=phase, owner_action="reconcile with reject")
    rid, agent_id = state["request_id"], state.get("agent_id")
    if (phase == "RESERVED" and rid == request_id_for_issue(task.repository, task.issue)
            and state.get("pr_url") == task.issue_url):
        # POST happens only after the RESERVED -> DISPATCHING write succeeds, and every
        # lease writer shares one concurrency group: this reservation was abandoned.
        controller.transition(rid, "RESERVED", "IDLE")
        return _out("reconcile", "RESERVATION_CANCELLED", request_id=rid,
                    reason="abandoned_reservation_never_reached_provider")
    if phase == "DISPATCHING":
        if cursor_api is None:
            return _out("reconcile", "HOLD", reason="cursor_api_unavailable")
        found = reconcile_dispatching(cursor_api, agent_id)
        if found["state"] == "RUN_FOUND":
            controller.transition(rid, "DISPATCHING", "RUNNING", run_id=found["run_id"])
            return _out("reconcile", "RUNNING", run_id=found["run_id"])
        if found["state"] == "AGENT_ABSENT":
            controller.transition(rid, "DISPATCHING", "BLOCKED")
            return _out("reconcile", "BLOCKED", reason=found["reason"],
                        owner_action="reject with pr_url = " + str(state.get("source_issue_url")))
        return _out("reconcile", "HOLD", reason=found["reason"])
    if phase == "RUNNING":
        if cursor_api is None:
            return _out("observe", "HOLD", reason="cursor_api_unavailable")
        kwargs = {"max_polls": max_polls, "interval_s": interval_s}
        if sleep is not None:
            kwargs["sleep"] = sleep
        obs = observe_run(cursor_api, agent_id, state.get("run_id"), **kwargs)
        if obs["state"] in ("SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"):
            controller.transition(rid, "RUNNING", "VERIFYING")
            return _out("observe", "VERIFYING", observation=obs)
        return _out("observe", "HOLD", observation=obs)
    if phase == "VERIFYING":
        try:
            queue_doc = cursor_queue.load(store, snap)
        except Exception as exc:  # noqa: BLE001 - never verify without the pinned evidence
            return _out("verify", "HOLD", reason="queue_unreadable_during_verification",
                        error_type=type(exc).__name__)
        try:
            return step_verifying(controller=controller, state=state, task=task, gh=gh,
                                  cursor_api=cursor_api, queue_doc=queue_doc,
                                  merge_transport=_merge_transport(gh), ci_polls=ci_polls,
                                  interval_s=interval_s, sleep=sleep)
        except (GitHubHTTPError, HTTPException, OSError) as exc:
            # Every write above is CAS and re-derived from GitHub on the next run.
            return _out("verify", "HOLD", reason="github_read_unavailable",
                        error_type=type(exc).__name__)
    return _out("observe", "OWNER_ACTION", reason="lease_blocked", lease_phase=phase,
                owner_action="reject after verifying the provider is quiescent")


def reject(*, store: Any, gh: Any, cursor_api: Any, request_id: str,
           expected_lease_sha: str, pr_url: str, owner_authorized: bool) -> dict[str, Any]:
    """Owner-authorized, evidence-checked, CAS-bound, idempotent rejected release."""
    if owner_authorized is not True:
        return _out("reject", "STOP", reason="owner_authorization_missing")
    snap = store.read()
    state = snap.state
    if state.get("phase") == "IDLE":
        if fingerprint(request_id) in state.get("consumed_request_hashes", []):
            return _out("reject", "ALREADY_RELEASED", lease_sha=snap.sha)
        return _out("reject", "STOP", reason="lease_idle_request_unknown")
    if snap.sha != expected_lease_sha:
        return _out("reject", "STOP", reason="stale_lease_revision",
                    observed_lease_sha=snap.sha, revision=state.get("revision"))
    if state.get("request_id") != request_id or state.get("pr_url") != pr_url:
        return _out("reject", "STOP", reason="lease_identity_mismatch")
    if state.get("phase") not in ("VERIFYING", "BLOCKED"):
        return _out("reject", "STOP", reason="lease_phase_not_terminal", lease_phase=state.get("phase"))
    source = state.get("source_issue_url") or ""
    repo = "/".join(source.split("/")[3:5])
    if not any(t.repository == repo for t in registry()):
        return _out("reject", "STOP", reason="lease_repository_not_allowlisted")

    # Rejection evidence (runtime): PR closed unmerged, or no Cursor PR exists.
    match = PR_URL.fullmatch(pr_url)
    if match:
        if match.group(1) != repo:
            return _out("reject", "STOP", reason="pr_not_in_lease_repository")
        pr = gh.get_json(f"/repos/{repo}/pulls/{match.group(2)}")
        rejection = (isinstance(pr, dict) and pr.get("state") == "closed"
                     and pr.get("merged") is not True)
        if not rejection:
            return _out("reject", "STOP", reason="pr_not_closed_unmerged")
    elif pr_url == source:
        open_prs = open_pull_requests(gh, repo)
        if open_prs is None or any(str((p.get("head") or {}).get("ref", "")).startswith("cursor/")
                                   for p in open_prs):
            return _out("reject", "STOP", reason="open_cursor_pr_may_exist")
    else:
        return _out("reject", "STOP", reason="unsupported_lease_target")

    # Provider evidence (runtime): no managed execution may still be active.
    run_id, agent_id = state.get("run_id"), state.get("agent_id")
    actions_run = github_actions_run_id(run_id)
    if actions_run is not None:
        run = gh.get_json(f"/repos/{LEASE_REPO}/actions/runs/{actions_run}")
        if not (isinstance(run, dict) and run.get("status") == "completed"):
            return _out("reject", "STOP", reason="legacy_executor_run_not_completed")
    else:
        if cursor_api is None:
            return _out("reject", "STOP", reason="cursor_api_unavailable")
        quiet = provider_quiescent(cursor_api, agent_id)
        if quiet["quiescent"] is not True:
            return _out("reject", "STOP", reason="provider_not_quiescent", detail=quiet)
    try:
        released = Controller(store).release_rejected(
            request_id, expected_sha=expected_lease_sha, pr_url=pr_url,
            provider_terminal=True, rejection_verified=True, manual_approval=True)
    except LeaseError as exc:  # includes RefConflict: never retried
        return _out("reject", "STOP", reason="lease_write_refused", error=str(exc))
    return _out("reject", released, request_id=request_id)


def reconcile_queue(store: Any, gh: Any, doc: Mapping[str, Any], *,
                    workflow_run_id: str) -> dict[str, Any] | None:
    """Repair queue bookkeeping left behind by an interrupted run, from evidence only.

    Returns None (nothing to do), a RECONCILED record, or a STOP that must end the
    run without writing, so an unreadable fact never becomes a permanent BLOCKED.
    Never launches and never releases or acquires the lease.
    """
    head = cursor_queue.next_task(doc)
    if head is None:
        return None
    entry = doc["progress"][str(head.issue)]
    snap = store.read()
    phase = snap.state.get("phase")
    if (entry["state"] == "PENDING" and phase != "IDLE"
            and snap.state.get("request_id") == request_id_for_issue(head.repository, head.issue)):
        written = cursor_queue_ops.sync_progress(store, doc, {}, workflow_run_id=workflow_run_id)
        return None if written is None else _out("reconcile_queue", "RECONCILED",
                                                  issue=head.issue, progress="RUNNING")
    evidence = entry["evidence"]
    rid = evidence.get("request_id")
    reader = getattr(store, "released_target", None)
    if entry["state"] != "RUNNING" or phase != "IDLE" or not rid or reader is None:
        return None

    def record(state: str, facts: Mapping[str, Any]) -> dict[str, Any]:
        cursor_queue.set_progress(store, head.issue, state,
                                  {**facts, "reconciled": True, "workflow_run_id": workflow_run_id},
                                  expected_spec_digest=doc["spec_digest"])
        return _out("reconcile_queue", "RECONCILED", issue=head.issue, progress=state,
                    reason=facts.get("reason"), pr_number=facts.get("pr_number"))

    try:
        # Unreadable history raises (retry later); readable history that proves
        # nothing is final, because the protected chain is immutable.
        target = reader(snap, rid)
        if target is None:
            return record("BLOCKED", {"reason": "release_history_unproven", "request_id": rid})
        if "/issues/" in target:
            return None  # released without any PR: sync_progress records BLOCKED
        match = PR_URL.fullmatch(target)
        number = int(match.group(2)) if match else None
        accepted, merge_sha = evidence.get("verified_head"), evidence.get("verified_merge_sha")
        if (match is None or match.group(1) != head.repository or not accepted or not merge_sha
                or evidence.get("bound_pr") != number):
            # Never rebuild the accepted head from what the PR shows today.
            return record("BLOCKED", {"reason": "released_without_verified_head_evidence",
                                      "pr_number": number})
        verdict = evaluate(gh, head, pr_number=number, bound_head_sha=accepted,
                           trusted_merger=_trusted_merger(doc))
        if verdict["status"] == "INTEGRATED":
            if (verdict["merge_sha"] != merge_sha
                    or (accepted != evidence.get("bound_head") and verdict["merged_by"] != OWNER)):
                return record("BLOCKED", {"reason": "release_reconciliation_mismatch",
                                          "pr_number": number})
            return record("DONE", {"pr_number": number, "exact_head": accepted,
                                   "merge_sha": merge_sha})
        if verdict["reason"] in ("pr_head_moved_after_binding", "pr_closed_without_merge",
                                 "pr_scope_violation"):
            return record("BLOCKED", {"reason": "release_reconciliation_mismatch",
                                      "pr_number": number})
        # Includes merged_by_non_owner: this workflow may simply not know the merge actor.
        return _out("reconcile_queue", "STOP", issue=head.issue,
                    reason="release_reconciliation_inconclusive", acceptance=verdict)
    except Exception as exc:  # noqa: BLE001 - unknown => keep RUNNING, retry later
        return _out("reconcile_queue", "STOP", issue=head.issue,
                    reason="release_reconciliation_unavailable", error_type=type(exc).__name__)


def _live() -> tuple[Any, Any, Any] | None:
    from cursor_readonly import CursorReadError, from_environment
    from trusted_github_evidence import LiveGitHub

    token = os.environ.get("AI_ENG_LEASE_WRITER_TOKEN")
    gh_token = os.environ.get("GH_TOKEN")
    if not token or not gh_token:
        return None
    try:
        cursor_api = from_environment() if os.environ.get("CURSOR_API_KEY") else None
    except CursorReadError:
        cursor_api = None
    return GitHubRefStore(LEASE_REPO, token, LEASE_REF), LiveGitHub(gh_token), cursor_api


def _queue_summary(doc: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    head = cursor_queue.next_task(doc)
    return {"queue_id": doc["spec"]["queue_id"], "revision": doc["revision"],
            "repository": doc["spec"]["repository"], "spec_digest": doc["spec_digest"],
            "authorization": doc["authorization"],
            "owner_signature": None if "owner_signature" not in doc else
            {k: doc["owner_signature"][k] for k in
             ("authorization_id", "key_fingerprint", "envelope_digest")},
            "accept_subagent_risk": doc["spec"]["accept_subagent_risk"],
            "max_launches": doc["spec"]["max_launches"],
            "control": doc["control"]["state"], "policy": doc["spec"]["policy"],
            "tasks": [{"issue": t["issue"], "order": t["order"],
                       "state": doc["progress"][str(t["issue"])]["state"],
                       "allowed_paths": t["allowed_paths"],
                       "required_checks": t["required_checks"]} for t in doc["spec"]["tasks"]],
            "next": None if head is None else head.issue}


_HEAD_SET_BY_QUEUE: dict[str, str] = {}


def _load_queue(store: Any) -> dict[str, Any] | None:
    """Queue from the lease ref tree; activates its tasks. QueueError = STOP."""
    doc = cursor_queue.load(store, store.read())
    if doc is not None:
        activate(cursor_queue.validate_document(doc))
        head = cursor_queue.next_task(doc)
        # The queue head decides. An externally supplied value is kept, but a value
        # this function set on an earlier load is stale once the head advances.
        current = os.environ.get("AI_ENG_OWNER_GO_ISSUE")
        if head is not None and (not current or current == _HEAD_SET_BY_QUEUE.get("issue")):
            os.environ["AI_ENG_OWNER_GO_ISSUE"] = _HEAD_SET_BY_QUEUE["issue"] = str(head.issue)
    return doc


def _prepare_main(args: Any, gh: Any = None) -> dict[str, Any]:
    """Read-only task preparation (#229): proposal only, no lease, no POST, no writer."""
    from trusted_github_evidence import LiveGitHub

    if os.environ.get("AI_ENG_LEASE_WRITER_TOKEN"):
        return _out("prepare", "STOP", reason="writer_credential_in_readonly_job")
    if not owner_workflow_env_ok(operation=READONLY_OPERATION):
        return _out("prepare", "STOP", reason="readonly_workflow_context_missing_or_untrusted")
    if gh is None:
        token = os.environ.get("GH_TOKEN")
        if not token:
            return _out("prepare", "STOP", reason="github_token_missing")
        gh = LiveGitHub(token)
    try:
        issues = [int(x) for x in args.issues.split(",")]
        result = cursor_task_prep.prepare(gh, args.repository, issues, queue_id=args.queue_id)
        if result["outcome"] == "PREPARED":
            # Acceptance: the proposal must validate through the real submit path unedited.
            spec = cursor_queue_ops.build_spec(gh, result["queue_request"])
            result["validated_spec_tasks"] = [t["issue"] for t in spec["tasks"]]
    except (ValueError, TypeError, cursor_queue.QueueError) as exc:
        return _out("prepare", "STOP", reason="prepare_refused", detail=str(exc))
    return _out("prepare", result["outcome"], **{k: v for k, v in result.items() if k != "outcome"})


def _readonly_main() -> dict[str, Any]:
    """No lease-writer token is read; a present one is refused (wrong job)."""
    from cursor_readonly import CursorReadError, from_environment
    from trusted_github_evidence import LiveGitHub

    if os.environ.get("AI_ENG_LEASE_WRITER_TOKEN"):
        return _out("preflight", "STOP", reason="writer_credential_in_readonly_job")
    if not owner_workflow_env_ok(operation=READONLY_OPERATION):
        return _out("preflight", "STOP", reason="readonly_workflow_context_missing_or_untrusted")
    gh_token = os.environ.get("GH_TOKEN")
    if not gh_token:
        return _out("preflight", "STOP", reason="github_token_missing")
    # Authenticated read (the job's read-only GITHUB_TOKEN): a write would be refused.
    store = GitHubRefStore(LEASE_REPO, gh_token, LEASE_REF)
    try:
        doc = _load_queue(store)
    except LeaseError as exc:
        return _out("preflight", "STOP", reason="queue_unreadable_or_invalid", detail=str(exc),
                    read_only=True)
    try:
        cursor_api = from_environment() if os.environ.get("CURSOR_API_KEY") else None
    except CursorReadError:
        cursor_api = None
    gh = LiveGitHub(gh_token)
    if readonly_context_from_env() is not None:
        dispatch = _live_dispatch(gh, cursor_api, bootstrap=True, previous_pr=None,
                                  readonly=True, queue_doc=doc)
    else:
        def dispatch(_state: Mapping[str, Any]) -> dict[str, Any]:
            return {"decision": "STOP", "reason": "no_queue_task_to_evaluate"}
    result = readonly_preflight(lease_state_reader=lambda: store.read().state,
                                cursor_api=cursor_api, dispatch=dispatch)
    if owner_authorization.required():
        result = {**result, "owner_authorization": owner_authorization.report(doc, gh)}
    return {**result, "queue": _queue_summary(doc)}


def _tick_gate_main() -> dict[str, Any]:
    """Read-only gate job of the bounded-batch tick (#230 B): no writer token, no environment.

    Output is only ``act`` plus a public-safe reason; an untrusted trigger, a missing
    or non-batch queue, or any doubt is a NO-OP that never reaches the privileged job.
    """
    import cursor_batch_tick

    if os.environ.get("AI_ENG_LEASE_WRITER_TOKEN"):
        return _out("tick-gate", "STOP", reason="writer_credential_in_readonly_job", act=False)
    gh_token = os.environ.get("GH_TOKEN")
    if not gh_token:
        return _out("tick-gate", "STOP", reason="github_token_missing", act=False)
    try:
        store = GitHubRefStore(LEASE_REPO, gh_token, LEASE_REF)
        doc = _load_queue(store)
        lease = store.read().state
        gate = cursor_batch_tick.tick_gate(doc, lease)
    except Exception as exc:  # noqa: BLE001 - any doubt => no-op
        noop = _out("tick-gate", "NOOP", reason="queue_or_lease_unreadable", act=False,
                    detail=type(exc).__name__)
        cursor_run_report.emit(noop, doc=None, lease=None)
        return noop
    result = _out("tick-gate", "ACT" if gate["act"] else "NOOP", **gate)
    cursor_run_report.emit(result, doc=doc, lease=lease)
    return result


def _live_dispatch(gh: Any, cursor_api: Any, *, bootstrap: bool,
                   previous_pr: int | None,
                   readonly: bool = False,
                   queue_doc: Mapping[str, Any] | None = None,
                   context: Callable[[Mapping[str, Any]], Any] | None = None
                   ) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    from cursor_protected_dispatch import _live_writers, live_main_sha
    from openhands_issue_contract import REPO as PILOT_REPOSITORY, live_preflight
    from trusted_github_evidence import collect_task_evidence

    def dispatch(lease_state: Mapping[str, Any]) -> dict[str, Any]:
        if context is not None:  # bounded-batch tick: re-gated from the live queue each time
            ctx = context(lease_state)
            if isinstance(ctx, dict):  # the gate's own reason, e.g. queue_complete
                return ctx
        else:
            ctx = readonly_context_from_env() if readonly else protected_context_from_env()
        task = task_for_context(ctx)
        if task is None:
            return {"decision": "STOP", "reason": "protected_workflow_context_missing_or_untrusted"}
        boot, prev, binding = bootstrap, previous_pr, None
        if (queue_doc() if callable(queue_doc) else queue_doc) is None and not readonly:
            # New paid work comes only from an owner-authorized queue (#226).
            return {"decision": "STOP", "reason": "no_queue_submitted"}
        doc_now = queue_doc() if callable(queue_doc) else queue_doc
        if doc_now is not None:
            queue_doc_ = doc_now
            gate = cursor_queue_ops.dispatch_gate(queue_doc_, task)
            if gate is not None and not readonly:
                return {"decision": "STOP", "reason": gate}
            prev = cursor_queue_ops.previous_pr(queue_doc_)
            boot = prev is None
            binding = cursor_queue_ops.binding(queue_doc_, task)
        collected = collect_task_evidence(task.repository, task.issue, transport=gh)

        def preflight() -> dict[str, Any]:
            # The pilot's own preflight: issue numbers are unique only per repository.
            if (task.repository, task.issue) == (PILOT_REPOSITORY, 220):
                return live_preflight()
            facts = collected.get("observed_facts") or {}
            if collected.get("status") != "OBSERVED":
                return {"decision": "STOP", "reason": "issue_evidence_unavailable"}
            return {"decision": "STOP", "reason": "scope_preflight_passed_but_live_gates_unverified"
                    if facts.get("issue_state") == "open" else "issue_not_open"}

        def builder(*, task, main_sha, lease_state, inventory):
            del inventory  # provider evidence already enforced by the permit
            return build_launch_bundle(gh, task, collected=collected, main_sha=main_sha,
                                       lease_state=lease_state,
                                       owner_bootstrap_authorized=boot,
                                       previous_pr_number=prev, queue_doc=doc_now,
                                       trusted_actor=os.environ.get("AI_ENG_TARGET_MERGE_ACTOR") if not readonly else None)

        # Read-only: no writer, no POST client, no attestations, whatever the
        # activation flag or environment says. The permit can never be complete.
        controller, cursor_create = (None, None) if readonly else _live_writers()
        return run_gates_only(
            ctx, issue_preflight=preflight, lease_state_reader=lambda: dict(lease_state),
            main_sha_reader=lambda: live_main_sha(task), cursor_api=cursor_api,
            attestations={} if readonly else attestations_from_env(), bundle_builder=builder,
            controller=controller, cursor_create=cursor_create,
            queue_binding=None if readonly else binding,
            target_reader=None if readonly else gh)

    return dispatch


def readonly_context_from_env() -> ProtectedCursorContext | None:
    """Owner/main/attempt-1 context for the owner-free diagnostics job.

    Requires AI_ENG_APPROVED_OPERATION == READONLY_OPERATION, so the privileged
    context reader rejects the same environment. The gate evaluation sees the
    privileged operation only to report what that run would check; readonly
    dispatch passes no writer and no attestations, so nothing can launch.
    """
    if not owner_workflow_env_ok(operation=READONLY_OPERATION):
        return None
    raw = os.environ.get("AI_ENG_OWNER_GO_ISSUE", "")
    task = task_for_issue_number(int(raw)) if raw.isdigit() else None
    if task is None:
        return None
    return ProtectedCursorContext(
        repository=os.environ["GITHUB_REPOSITORY"], actor=os.environ["GITHUB_ACTOR"],
        ref=os.environ["GITHUB_REF"], event_name=os.environ["GITHUB_EVENT_NAME"],
        run_attempt=os.environ["GITHUB_RUN_ATTEMPT"], operation=APPROVED_OPERATION,
        owner_go_issue=task.issue, workflow_run_id=os.environ["GITHUB_RUN_ID"],
        execute_cursor_requested=False)


def readonly_preflight(*, lease_state_reader: Callable[[], Mapping[str, Any]],
                       cursor_api: Any,
                       dispatch: Callable[[Mapping[str, Any]], dict[str, Any]]) -> dict[str, Any]:
    """Owner-free diagnostics: public lease read, gates, GET-only provider evidence.

    Never acquires or writes the lease and never POSTs (see readonly dispatch).
    Attestation-gated permit items are reported apart from the rest, because
    only the privileged environment holds the owner attestations.
    """
    try:
        state = lease_state_reader()
    except (ValueError, TypeError, KeyError, OSError) as exc:
        return _out("preflight", "STOP", reason="lease_state_unreadable",
                    error_type=type(exc).__name__, read_only=True)
    phase = state.get("phase")
    gates = None
    if phase == "IDLE":
        r = dispatch(state)
        missing = list(r.get("permit_missing_evidence") or [])
        gates = {
            "decision": r.get("decision"), "reason": r.get("reason"),
            "cursor_post_attempted": r.get("cursor_post_attempted"),
            "request_id": r.get("request_id"),
            "missing_excluding_attestations": sorted(m for m in missing
                                                     if m not in ATTESTATION_GATED),
            "attestation_gated_items": sorted(m for m in missing if m in ATTESTATION_GATED),
            "cursor_provider_evidence": r.get("cursor_provider_evidence"),
        }
    # Observation only: never feeds a permit (the privileged run re-reads it
    # under the account-scope attestation before any launch).
    inventory = (global_run_preflight(cursor_api, global_account_scope_verified=True)
                 if cursor_api is not None else None)
    # #206 acceptance evidence: provider-measured tokens for the leased run.
    # GET only; charged cost is never inferred (always UNKNOWN).
    usage = None
    if cursor_api is not None and state.get("agent_id") and state.get("run_id"):
        try:
            usage = token_usage_readonly(cursor_api, state["agent_id"], state["run_id"])
        except CursorReadError as exc:
            usage = {"status": "UNAVAILABLE", "detail": str(exc), "charged_cost": "UNKNOWN"}
    return _out("preflight", "READ_ONLY", read_only=True, lease_phase=phase,
                lease_revision=state.get("revision"), lease_request_id=state.get("request_id"),
                gates=gates, cursor_inventory_observed=inventory, token_usage=usage,
                attestations="evaluated_only_in_privileged_run")


def _progressing(result: Mapping[str, Any], *, continuation: bool = False) -> bool:
    """True only when the next lifecycle step needs no owner decision."""
    step, outcome = result.get("step"), result.get("outcome")
    if continuation and step == "verify" and outcome == "RELEASED":
        return True  # sequential continuation inside the authorized queue
    if step == "dispatch":
        return (result.get("result") or {}).get("decision") == "STARTED"
    if step == "reconcile":
        return outcome == "RUNNING"
    if step == "observe":
        return outcome == "VERIFYING" or (
            outcome == "HOLD" and (result.get("observation") or {}).get("state") == "IN_PROGRESS")
    return False


def advance_until_owner_action(
        *, max_steps: int,
        advance_once: Callable[[Callable[[Mapping[str, Any]], dict[str, Any]]], dict[str, Any]],
        dispatch: Callable[[Mapping[str, Any]], dict[str, Any]],
        continuation: bool = False,
        after_step: Callable[[dict[str, Any]], None] | None = None,
        dispatch_window_s: float | None = None, step_window_s: float | None = None,
        clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Chain lifecycle steps inside ONE owner-approved privileged run.

    ``continuation`` (queue policy ``sequential``) allows another dispatch after a
    verified release; the dispatch gate re-reads progress via ``after_step`` first,
    so nothing is skipped, repeated or launched past the authorization.

    Bounded standing authorization: the deployment approval covers dispatch ->
    observe -> verify for the registered task, and stops at the first step that
    needs the owner (merge, reject, ambiguity) or at max_steps. At most one
    dispatch per run: a later IDLE lease (e.g. after release) never launches.
    """
    if type(max_steps) is not int or not 1 <= max_steps <= MAX_STEPS_PER_RUN:
        return _out("advance", "STOP", reason="invalid_step_budget")
    dispatched: list[bool] = []
    started = clock()

    def dispatch_once(state: Mapping[str, Any]) -> dict[str, Any]:
        if dispatched and not continuation:
            return {"decision": "STOP", "reason": "one_dispatch_per_run",
                    "cursor_post_attempted": False}
        if dispatch_window_s is not None and clock() - started > dispatch_window_s:
            # A job killed mid-dispatch strands the lease; start it in a fresh run.
            return {"decision": "STOP", "reason": "run_time_budget_insufficient_for_dispatch",
                    "cursor_post_attempted": False}
        dispatched.append(True)
        return dispatch(state)

    trail: list[dict[str, Any]] = []
    result: dict[str, Any] = {}
    for _ in range(max_steps):
        result = advance_once(dispatch_once)
        if after_step is not None:
            after_step(result)
        trail.append({"step": result.get("step"), "outcome": result.get("outcome"),
                      "reason": result.get("reason")
                      or (result.get("result") or {}).get("reason")})
        if not _progressing(result, continuation=continuation):
            break
        if step_window_s is not None and clock() - started > step_window_s:
            result = {**result, "stopped_by": "run_time_budget"}
            break
    return {**result, "lifecycle_steps": trail}


def _submit_main(store: Any, gh: Any, args: Any) -> dict[str, Any]:
    if not owner_workflow_env_ok(operation=APPROVED_OPERATION):
        return _out("queue", "STOP", reason="protected_workflow_context_missing_or_untrusted")
    run_id, actor = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_ACTOR"]
    expected = None if args.expected_queue_revision in (None, "", "none") \
        else int(args.expected_queue_revision)
    try:
        if args.action == "submit-queue" and owner_authorization.required():
            # The signed bundle is the whole request: no unsigned field is accepted.
            if args.request_json or args.repository or expected is not None:
                raise ValueError("this control plane accepts only a signed authorization")
            doc = owner_authorization.admit(gh, store, args.signed_authorization,
                                            workflow_run_id=run_id, actor=actor)
        elif args.action == "submit-queue":
            if args.signed_authorization:
                raise ValueError("signed authorizations belong to the private control plane")
            request = json.loads(args.request_json)
            # The repository arrives only through a choice input limited to public
            # targets; free text can never name a private repository (#226).
            if not isinstance(request, dict) or "repository" in request or not args.repository:
                raise ValueError("repository must come from the repository input only")
            spec = cursor_queue_ops.build_spec(gh, {**request, "repository": args.repository})
            doc = cursor_queue.submit(store, spec, workflow_run_id=run_id, actor=actor,
                                      expected_queue_revision=expected)
        elif args.action == "control-queue":
            doc = cursor_queue.set_control(store, args.control, workflow_run_id=run_id, actor=actor,
                                           expected_queue_revision=int(args.expected_queue_revision))
        else:
            order = [int(x) for x in args.issue_order.split(",")]
            doc = cursor_queue.reorder(store, order, workflow_run_id=run_id, actor=actor,
                                       expected_queue_revision=expected)
    except (LeaseError, ValueError, TypeError) as exc:
        return _out("queue", "STOP", reason="queue_change_refused", detail=str(exc))
    return _out("queue", "QUEUE_WRITTEN", queue=_queue_summary(doc))


def _report(result: Mapping[str, Any], store: Any, doc: Mapping[str, Any] | None,
            started: float) -> None:
    """Operator summary on stderr and the Actions step summary; stdout is unchanged."""
    try:
        lease = store.read().state
    except Exception:  # noqa: BLE001 - reporting never changes an outcome
        lease = None
    cursor_run_report.emit(result, doc=doc, lease=lease,
                           duration_ms=int((time.monotonic() - started) * 1000))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    adv = sub.add_parser("advance")
    adv.add_argument("--bootstrap", action="store_true")
    adv.add_argument("--previous-pr", type=int)
    adv.add_argument("--max-polls", type=int, default=10)
    adv.add_argument("--max-steps", type=int, default=1)
    rej = sub.add_parser("reject")
    rej.add_argument("--request-id", required=True)
    rej.add_argument("--expected-lease-sha", required=True)
    rej.add_argument("--pr-url", required=True)
    sub.add_parser("preflight")
    sub.add_parser("tick-gate")
    tick = sub.add_parser("tick")
    tick.add_argument("--max-polls", type=int, default=10)
    tick.add_argument("--max-steps", type=int, default=8)
    prep = sub.add_parser("prepare")
    prep.add_argument("--repository", required=True)
    prep.add_argument("--issues", required=True)
    prep.add_argument("--queue-id", required=True)
    subq = sub.add_parser("submit-queue")
    subq.add_argument("--request-json", default="")
    subq.add_argument("--signed-authorization", default="")
    subq.add_argument("--repository", default="")
    subq.add_argument("--expected-queue-revision")
    ctl = sub.add_parser("control-queue")
    ctl.add_argument("--control", required=True, choices=sorted(cursor_queue.CONTROL_ACTIONS))
    ctl.add_argument("--expected-queue-revision", required=True)
    reo = sub.add_parser("reorder-queue")
    reo.add_argument("--issue-order", required=True)
    reo.add_argument("--expected-queue-revision", required=True)
    args = parser.parse_args(argv)
    if args.action == "preflight":
        result = _readonly_main()
        print(json.dumps(result, sort_keys=True, default=str))
        return 0 if result.get("outcome") == "READ_ONLY" else 3
    if args.action == "tick-gate":
        result = _tick_gate_main()
        print(json.dumps(result, sort_keys=True, default=str))
        return 0 if result.get("outcome") in ("ACT", "NOOP") else 3
    if args.action == "prepare":
        result = _prepare_main(args)
        print(json.dumps(result, sort_keys=True, default=str))
        return 0 if result.get("outcome") in ("PREPARED", "NEEDS_OWNER") else 3
    live = _live()
    if live is None:
        missing = _out("setup", "STOP", reason="github_tokens_missing")
        cursor_run_report.emit(missing, doc=None, lease=None)
        print(json.dumps(missing, sort_keys=True))
        return 3
    store, gh, cursor_api = live
    if args.action in ("submit-queue", "reorder-queue", "control-queue"):
        result = _submit_main(store, gh, args)
        _report(result, store, None, time.monotonic())
        print(json.dumps(result, sort_keys=True, default=str))
        return 0 if result.get("outcome") == "QUEUE_WRITTEN" else 3
    try:
        doc = _load_queue(store)
    except LeaseError as exc:
        result = _out(args.action, "STOP", reason="queue_unreadable_or_invalid", detail=str(exc))
        cursor_run_report.emit(result, doc=None, lease=None)
        print(json.dumps(result, sort_keys=True, default=str))
        return 3
    started = time.monotonic()
    box = {"doc": doc}  # live view: refreshed after every step, never trusted stale
    run_id_env = os.environ.get("GITHUB_RUN_ID", "")

    def record(step_result: dict[str, Any]) -> None:
        if box["doc"] is None:
            return
        try:
            cursor_queue_ops.sync_progress(store, box["doc"], step_result, workflow_run_id=run_id_env)
            box["doc"] = _load_queue(store)
        except LeaseError as exc:
            step_result["queue_progress_error"] = str(exc)
            box["persist_failed"] = True
            raise

    tick_ctx = None
    if args.action == "tick":
        # Re-evaluated inside the privileged job from the live queue: the gate job's
        # output is a hint, never authority. A tick has no bootstrap or previous_pr.
        import cursor_batch_tick

        gate = cursor_batch_tick.tick_gate(doc, store.read().state)
        tick_ctx = cursor_batch_tick.batch_context(doc, gate) if gate["act"] else None
        args.bootstrap, args.previous_pr = False, None
        if tick_ctx is None:
            noop = _out("tick", "NOOP", **gate)
            _report(noop, store, box["doc"], started)
            print(json.dumps(noop, sort_keys=True))
            return 0
        os.environ["AI_ENG_OWNER_GO_ISSUE"] = str(gate["issue"])
    tick_context = None
    if tick_ctx is not None:
        def tick_context(lease_state: Mapping[str, Any]) -> Any:
            import cursor_batch_tick

            live = box["doc"]
            g = cursor_batch_tick.tick_gate(live, lease_state)
            if g.get("act") and g.get("mode") == "dispatch":
                os.environ["AI_ENG_OWNER_GO_ISSUE"] = str(g["issue"])
                return cursor_batch_tick.batch_context(live, g)
            return {"decision": "STOP", "reason": g.get("reason") or g.get("mode"),
                    "issue": g.get("issue"), "cursor_post_attempted": False}
    if args.action in ("advance", "tick"):
        ctx = tick_ctx if args.action == "tick" else protected_context_from_env()
        if ctx is None:
            result = _out("advance", "STOP", reason="protected_workflow_context_missing_or_untrusted")
        else:
            sequential = (doc is not None
                          and doc["spec"]["policy"]["continuation"] == "sequential")
            tick = args.action == "tick"
            try:
                repaired = None
                if box["doc"] is not None:
                    repaired = reconcile_queue(store, gh, box["doc"], workflow_run_id=run_id_env)
                    if repaired is not None and repaired["outcome"] == "RECONCILED":
                        box["doc"] = _load_queue(store)
                if repaired is not None and repaired["outcome"] == "STOP":
                    result = repaired
                else:
                    result = advance_until_owner_action(
                        max_steps=args.max_steps,
                        advance_once=lambda once: advance(
                            store=store, gh=gh, cursor_api=cursor_api, ctx=ctx,
                            attestations=attestations_from_env(), dispatch=once,
                            max_polls=args.max_polls, ci_polls=args.max_polls),
                        dispatch=_live_dispatch(gh, cursor_api, bootstrap=args.bootstrap,
                                                previous_pr=args.previous_pr,
                                                queue_doc=lambda: box["doc"],
                                                context=tick_context),
                        continuation=sequential, after_step=record,
                        # Job limits: 25 min (tick) and 50 min (owner delivery).
                        dispatch_window_s=720 if tick else 1800,
                        step_window_s=1020 if tick else 2400)
                    if repaired is not None:
                        result = {**result, "queue_reconciliation": repaired}
            except LeaseError as exc:
                # The lease and queue hold the recoverable evidence; never dispatch stale.
                result = _out("advance", "STOP", detail=str(exc),
                              reason="queue_progress_persist_failed" if box.get("persist_failed")
                              else "lease_operation_failed")
            except Exception as exc:  # noqa: BLE001 - always end with a structured outcome
                # Type only: messages may carry provider content. A POST may have happened.
                result = _out("advance", "STOP", reason="unhandled_error",
                              error_type=type(exc).__name__, provider_outcome_known=False)
    else:
        result = reject(store=store, gh=gh, cursor_api=cursor_api, request_id=args.request_id,
                        expected_lease_sha=args.expected_lease_sha, pr_url=args.pr_url,
                        owner_authorized=owner_workflow_env_ok(operation=REJECT_OPERATION))
    # advance records progress after every step (an aggregated result would let an
    # earlier RELEASED be applied to a task dispatched later in the same run).
    if box["doc"] is not None and args.action not in ("advance", "tick"):
        try:
            cursor_queue_ops.sync_progress(store, box["doc"], result,
                                           workflow_run_id=run_id_env)
        except LeaseError as exc:
            result = {**result, "queue_progress_error": str(exc)}
    _report(result, store, box["doc"], started)
    print(json.dumps(result, sort_keys=True, default=str))
    return 0 if result.get("outcome") not in ("STOP",) else 3


if __name__ == "__main__":
    sys.exit(main())
