"""Bounded-batch continuation gate (#230, option B). Pure, offline, no credentials.

A *tick* is an automatic (scheduled) run of the delivery cycle. The only authority is
the reviewer-gated ``submit-queue`` that recorded ``policy.approval == "batch"`` bound to
the spec digest. A tick never creates authority; it may only continue what that
document already allows, and it is a NO-OP on any doubt:

* trusted identity: this repository's main branch, this exact workflow file, a schedule
  or manual dispatch (never pull_request, issue_comment, workflow_run of another file),
  first attempt, tick operation;
* the queue is valid, batch-approved, bound to the owner's reviewer-gated run, unexpired,
  and not STOPPED. PAUSED only lets an in-flight task be observed/verified: the dispatch
  gate (cursor_queue_ops.dispatch_gate) still refuses every new launch;
* a new launch additionally needs the queue head PENDING, dependencies DONE and the
  launch limit unused, exactly as for an owner-approved run.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Mapping

import cursor_queue as q
import cursor_queue_ops as ops
from control_plane import control_repo
from cursor_protected_dispatch import APPROVED_OPERATION, CONTROL_ACTOR, ProtectedCursorContext
from sequential_handoff import request_id_for_issue

BATCH_OPERATION = "cursor-batch-tick"
TICK_WORKFLOW = ".github/workflows/ai-eng-batch-tick.yml"
TICK_EVENTS = ("schedule", "workflow_dispatch")


def trusted_tick_env(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    repo = control_repo(env)
    return (env.get("GITHUB_REPOSITORY") == repo
            and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("GITHUB_WORKFLOW_REF") == f"{repo}/{TICK_WORKFLOW}@refs/heads/main"
            and env.get("GITHUB_EVENT_NAME") in TICK_EVENTS
            and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and bool(env.get("GITHUB_RUN_ID"))
            and env.get("AI_ENG_APPROVED_OPERATION") == BATCH_OPERATION)


def _noop(reason: str) -> dict[str, Any]:
    return {"act": False, "reason": reason, "cursor_post_attempted": False}


def tick_gate(doc: Mapping[str, Any] | None, lease_state: Mapping[str, Any],
              environ: Mapping[str, str] | None = None,
              now: datetime | None = None) -> dict[str, Any]:
    """{"act": True, "issue": n} only if a tick may continue the authorized batch."""
    if not trusted_tick_env(environ):
        return _noop("untrusted_trigger")
    if doc is None:
        return _noop("no_queue")
    try:
        q.validate_document(doc)
    except q.QueueError:
        return _noop("queue_invalid")
    if doc["spec"]["policy"].get("approval") != "batch":
        return _noop("not_batch_authorized")
    auth = doc["authorization"]
    if auth["environment"] != "ai-eng-lease-owner" or auth["actor"] != CONTROL_ACTOR:
        return _noop("authorization_not_owner_reviewed")
    if doc["control"]["state"] == "STOPPED":
        return _noop("queue_stopped")
    head = q.next_task(doc)
    if head is None:
        return _noop("queue_complete")
    progress = doc["progress"][str(head.issue)]["state"]
    if lease_state.get("phase") == "IDLE":
        if progress == "RUNNING" and ops.authorization_gate(doc, now) is None:
            # Interrupted after release: only GitHub/lease evidence may record the outcome.
            return {"act": True, "issue": head.issue, "mode": "reconcile_released",
                    "cursor_post_attempted": False}
        blocked = ops.dispatch_gate(doc, head, now)
        return _noop(blocked) if blocked else {"act": True, "issue": head.issue,
                                               "mode": "dispatch", "cursor_post_attempted": False}
    # Lease held: only the queue's own in-flight task may be continued.
    # A run can die after taking the lease but before recording RUNNING.
    unrecorded = (progress == "PENDING" and lease_state.get("request_id")
                  == request_id_for_issue(head.repository, head.issue))
    if (lease_state.get("source_issue_url") != head.issue_url
            or not (progress == "RUNNING" or unrecorded)):
        return _noop("lease_not_held_by_queue_task")
    blocked = ops.authorization_gate(doc, now)
    if blocked == "queue_authorization_expired":
        return _noop(blocked)  # in-flight work after expiry is the owner's to reconcile
    return {"act": True, "issue": head.issue, "mode": "continue_in_flight",
            "paused": blocked == "queue_paused", "cursor_post_attempted": False}


def batch_context(doc: Mapping[str, Any], gate: Mapping[str, Any],
                  environ: Mapping[str, str] | None = None) -> ProtectedCursorContext | None:
    """Context for the unchanged engine, only from a passing gate on a trusted tick."""
    env = os.environ if environ is None else environ
    if gate.get("act") is not True or not trusted_tick_env(env):
        return None
    return ProtectedCursorContext(
        repository=env["GITHUB_REPOSITORY"], actor=doc["authorization"]["actor"],
        ref=env["GITHUB_REF"], event_name=env["GITHUB_EVENT_NAME"], run_attempt="1",
        operation=APPROVED_OPERATION, owner_go_issue=gate["issue"],
        workflow_run_id=env["GITHUB_RUN_ID"], execute_cursor_requested=False)
