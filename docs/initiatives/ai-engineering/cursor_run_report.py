"""Operator-facing report of one delivery-cycle run. Observability only.

Reads the run result plus the queue and lease already read by the cycle; it never
feeds a gate. Output goes to the GitHub Actions step summary and stderr, so the
machine-readable JSON on stdout is unchanged. A green Actions job is NOT task
delivery: ``task_delivered`` is true only after a verified release.

Only allowlisted scalar fields are emitted (this repository's logs are public).
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any, Mapping, TextIO

# First match wins. Matched against "<outcome> <reason> <acceptance reason>".
RULES = (
    ("AUTHORIZATION_EXPIRED", r"authorization_expired"),
    ("AMBIGUOUS_EXTERNAL_STATE",
     r"cursor_create_result_unknown|returned_unknown_identity|lease_write_unknown|"
     r"lease_transition_unknown|unhandled_error|provider_identity_mismatch|"
     r"run_not_found_for_recorded|agent_without_verifiable_run|merge_not_verified"),
    ("COMPLETED", r"REJECTED_RELEASED|ALREADY_RELEASED|QUEUE_WRITTEN"),
    ("SECURITY_STOP",
     r"merged_by_non_owner|head_moved|out_of_scope|scope_violation|foreign_repository|"
     r"fork_or_other|context_missing_or_untrusted|ref_audit_failed|"
     r"untrusted_trigger|authorization_not_owner_reviewed|queue_invalid|"
     r"release_reconciliation_mismatch|"
     r"lease_ref_exclusive|writer_credential|merged_without_green"),
    ("RETRYABLE",
     r"RESERVATION_CANCELLED|after_reservation|after_authorization_check|inventory_not_clear|evidence_unavailable|"
     r"preflight_unavailable|sha_unavailable|lease_state_unreadable|merge_outcome_unknown|"
     r"release_reconciliation_(inconclusive|unavailable)|github_read_unavailable|"
     r"queue_unreadable_during|starting_sha_unverifiable|lease_operation_failed|"
     r"progress_persist_failed|queue_or_lease_unreadable|time_budget"),
    ("WAITING",
     r"required_ci_pending|queue_paused|agent_busy|lease_busy|provider_run_active|"
     r"provider_read_failed"),
    ("COMPLETED", r"queue_complete"),
    ("OWNER_ACTION_REQUIRED",
     r"OWNER_ACTION|BLOCKED|INTEGRATION_READY|already_consumed|queue_stopped|launch_limit|"
     r"owner_authorization_refused|"
     r"finance_or_scope_proof|activation_not_enabled|not_batch_authorized|"
     r"queue_head_blocked|queue_head_running|task_is_not_queue_head|dependency_not_done|"
     r"lease_not_held|active_run_without_progress|competing_open_prs|not_descended|"
     r"multiple_candidate|release_history_unproven|without_verified_head"),
    ("WAITING", r"^HOLD|NOOP"),
    ("READY", r"^ACT|STARTED|RUNNING|VERIFYING|RECONCILED"),
)
NEXT_ACTION = {
    "COMPLETED": "none",
    "READY": "continues in this run or the next tick",
    "WAITING": "next tick or owner advance re-reads the state",
    "RETRYABLE": "next tick or owner advance retries within the same authorization",
    "AUTHORIZATION_EXPIRED": "owner: reconcile in-flight work or submit a new queue",
    "OWNER_ACTION_REQUIRED": "owner decision required",
    "SECURITY_STOP": "owner: investigate before any further run",
    "AMBIGUOUS_EXTERNAL_STATE": "owner: reconcile from lease and provider; never re-POST",
    "BLOCKED": "owner: inspect the reason",
}
OWNER = frozenset({"AUTHORIZATION_EXPIRED", "OWNER_ACTION_REQUIRED", "SECURITY_STOP",
                   "AMBIGUOUS_EXTERNAL_STATE", "BLOCKED"})
SAFE = re.compile(r"[^A-Za-z0-9 _.,:;/#\[\]()=+-]")


def classify(text: str) -> str:
    for category, pattern in RULES:
        if re.search(pattern, text):
            return category
    return "BLOCKED"


def _clean(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    return SAFE.sub("?", str(value))[:200]


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def build(result: Mapping[str, Any], *, doc: Mapping[str, Any] | None,
          lease: Mapping[str, Any] | None, duration_ms: int | None = None,
          environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    inner, lease = _map(result.get("result")), _map(lease)
    acceptance = _map(result.get("acceptance"))
    trail = [_map(s) for s in result.get("lifecycle_steps") or []]
    reason = (inner.get("reason") or result.get("reason")
              or _map(result.get("observation")).get("reason") or acceptance.get("reason"))
    outcome = inner.get("decision") or result.get("outcome")
    category = classify(f"{outcome} {reason} {acceptance.get('reason')} "
                        f"{result.get('stopped_by') or ''}")
    if result.get("outcome") == "RELEASED":
        category = "COMPLETED"
    source = str(lease.get("source_issue_url") or "").rsplit("/", 1)[-1]
    spec = _map(_map(doc).get("spec"))
    tasks = spec.get("tasks") or []
    progress = _map(_map(doc).get("progress"))
    states = [_map(progress.get(str(t["issue"]))).get("state") for t in tasks]
    head = next((t["issue"] for t, s in zip(tasks, states) if s != "DONE"), None)
    issue = inner.get("issue") or result.get("issue") or (int(source) if source.isdigit() else head)
    position = next((t["order"] for t in tasks if t["issue"] == issue), None)
    pr = re.search(r"/pull/([0-9]+)$", str(result.get("pr") or lease.get("pr_url") or ""))
    attempted = inner.get("cursor_post_attempted", result.get("cursor_post_attempted"))
    if any(s.get("reason") == "single_new_issue_run_created" for s in trail):
        attempted = True  # this run launched, whatever its last step was
    expires = _map(spec.get("policy")).get("expires_at")
    try:
        left = int((datetime.strptime(expires, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                    - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        left = None
    known = inner.get("provider_outcome_known", result.get("provider_outcome_known"))
    if known is None and category == "AMBIGUOUS_EXTERNAL_STATE":
        known = False
    repair = _map(result.get("queue_reconciliation"))
    event = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "severity": "warning" if category in OWNER else "info",
        "event": "ai_eng.run", "component": "cursor_delivery_cycle",
        "workflow_run_id": env.get("GITHUB_RUN_ID"),
        "queue_id": spec.get("queue_id"), "queue_revision": _map(doc).get("revision"),
        "repository": spec.get("repository"), "issue": issue,
        "task_position": None if position is None else f"{position}/{len(tasks)}",
        "tasks_done": states.count("DONE") if tasks else None,
        "tasks_remaining": len(states) - states.count("DONE") if tasks else None,
        "launches_remaining": (spec["max_launches"] - sum(s != "PENDING" for s in states))
        if tasks else None,
        "authorization_expires_at": expires,
        "authorization_seconds_remaining": None if left is None else max(left, 0),
        "queue_reconciliation": None if not repair else
        f"{repair.get('progress')} {repair.get('reason') or ''}".strip(),
        "queue_control": _map(_map(doc).get("control")).get("state"),
        "lifecycle_stage": result.get("step"), "lease_phase": lease.get("phase"),
        "lease_revision": lease.get("revision"),
        "request_id": inner.get("request_id") or lease.get("request_id") or result.get("request_id"),
        "decision": category, "outcome": outcome, "reason_code": reason,
        "reason_detail": inner.get("inventory_detail") or inner.get("ref_audit_reason")
        or inner.get("handoff_reason") or result.get("detail") or result.get("error_type"),
        "retryable": category in ("RETRYABLE", "WAITING"),
        "owner_action_required": category in OWNER,
        "owner_action": result.get("owner_action"),
        "next_action": NEXT_ACTION[category],
        "task_delivered": any(s.get("outcome") == "RELEASED" for s in trail)
        or result.get("outcome") == "RELEASED",
        "provider_post_attempted": attempted,
        "provider_outcome_known": known,
        "provider_run_id": inner.get("run_id") or lease.get("run_id"),
        "pr_number": int(pr.group(1)) if pr else result.get("pr_number"),
        "ci_status_all_required_checks": acceptance.get("ci"),
        "integration_status": acceptance.get("status"),
        "exact_head": acceptance.get("exact_head"), "merge_sha": acceptance.get("merge_sha"),
        "duration_ms": duration_ms,
    }
    event = {k: _clean(v) for k, v in event.items()}
    event["steps"] = [_clean(f"{s.get('step')}:{s.get('outcome')}:{s.get('reason')}")
                      for s in trail]
    return event


def markdown(event: Mapping[str, Any]) -> str:
    delivered = "yes" if event.get("task_delivered") else "no"
    lines = [f"## AI Engineering: {event['decision']} (task delivered this run: {delivered})",
             "", "| field | value |", "| --- | --- |"]
    lines += [f"| {k} | {v} |" for k, v in event.items()
              if k not in ("steps", "event", "component") and v is not None]
    if event.get("steps"):
        lines += ["", "Steps: " + " -> ".join(event["steps"])]
    return "\n".join(lines) + "\n"


def emit(result: Mapping[str, Any], *, doc: Mapping[str, Any] | None,
         lease: Mapping[str, Any] | None, duration_ms: int | None = None,
         environ: Mapping[str, str] | None = None, stream: TextIO | None = None) -> None:
    """Best effort: a reporting failure must never change what the cycle did."""
    env = os.environ if environ is None else environ
    out = sys.stderr if stream is None else stream
    try:
        if not env.get("GITHUB_ACTIONS") and not env.get("GITHUB_STEP_SUMMARY"):
            return
        event = build(result, doc=doc, lease=lease, duration_ms=duration_ms, environ=env)
        print("AI_ENG_EVENT " + json.dumps(event, sort_keys=True), file=out)
        if event["owner_action_required"]:
            print(f"::warning title=AI Engineering {event['decision']}::"
                  f"issue {event['issue']}: {event['reason_code']}", file=out)
        path = env.get("GITHUB_STEP_SUMMARY")
        if path:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(markdown(event))
    except Exception as exc:  # noqa: BLE001
        try:
            print("AI_ENG_EVENT_UNAVAILABLE " + type(exc).__name__, file=out)
        except Exception:  # noqa: BLE001 - even a closed stream changes nothing
            pass
