"""Shared control contract (#233): the ONLY operations any client may request.

ChatGPT, the CLI and the Control Center all produce exactly these workflow
dispatches. A client never writes the lease/queue, never holds a provider credential and
never starts an agent by itself: privileged operations stay behind the reviewer-gated
workflow environment (an approval request, not an authorization). Pure; no I/O.
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

DELIVERY = "ai-eng-cursor-delivery.yml"
PROBE = "ai-eng-cursor-api-probe.yml"
QUEUE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
REVISION = re.compile(r"(none|[1-9][0-9]{0,8})\Z")
ISSUES = re.compile(r"[1-9][0-9]{0,8}(,[1-9][0-9]{0,8}){0,19}\Z")
PUBLIC_TARGETS = ("DaniilSydorenko/haversine-geolocation",)  # private targets: private control plane

# name -> (workflow, fixed inputs, caller inputs, reviewer approval required)
OPERATIONS: dict[str, dict[str, Any]] = {
    "inspect": {"workflow": PROBE, "fixed": {"action": "preflight"}, "inputs": (),
                "approval": False, "effect": "read-only queue, lease and provider state"},
    "prepare": {"workflow": PROBE, "fixed": {"action": "prepare"},
                "inputs": ("prepare_repository", "prepare_issues", "prepare_queue_id"),
                "approval": False, "effect": "read-only proposal; writes nothing"},
    "submit": {"workflow": DELIVERY, "fixed": {"action": "submit-queue"},
               "inputs": ("queue_repository", "queue_request", "expected_queue_revision"),
               "approval": True, "effect": "records an owner-authorized queue; zero provider POST"},
    "reorder": {"workflow": DELIVERY, "fixed": {"action": "reorder-queue"},
                "inputs": ("issue_order", "expected_queue_revision"),
                "approval": True, "effect": "reorders PENDING tasks of the current revision"},
    "pause": {"workflow": DELIVERY, "fixed": {"action": "control-queue", "queue_control": "pause"},
              "inputs": ("expected_queue_revision",), "approval": True,
              "effect": "blocks new dispatch; no provider cancellation claimed"},
    "resume": {"workflow": DELIVERY, "fixed": {"action": "control-queue", "queue_control": "resume"},
               "inputs": ("expected_queue_revision",), "approval": True, "effect": "re-enables dispatch"},
    "stop": {"workflow": DELIVERY, "fixed": {"action": "control-queue", "queue_control": "stop"},
             "inputs": ("expected_queue_revision",), "approval": True,
             "effect": "terminal; blocks all further dispatch; no provider cancellation claimed"},
}


class ContractError(ValueError):
    pass


def _validate_request(raw: str) -> str:
    try:
        req = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ContractError("queue_request must be JSON") from exc
    if not isinstance(req, dict) or "repository" in req:
        raise ContractError("queue_request must be an object without 'repository' (use queue_repository)")
    issues, paths = req.get("issues"), req.get("allowed_paths")
    if (not isinstance(req.get("queue_id"), str) or not QUEUE_ID.fullmatch(req["queue_id"])
            or not isinstance(issues, list) or not issues
            or any(type(n) is not int or n <= 0 for n in issues)
            or not isinstance(paths, dict) or set(paths) != {str(n) for n in issues}):
        raise ContractError("queue_request needs queue_id, issues[] and allowed_paths keyed by issue number")
    return json.dumps(req, sort_keys=True, separators=(",", ":"))


def build_dispatch(operation: str, **inputs: str) -> dict[str, Any]:
    """Validated workflow dispatch for one operation, or ContractError."""
    spec = OPERATIONS.get(operation)
    if spec is None:
        raise ContractError("unknown operation")
    extra = set(inputs) - set(spec["inputs"])
    missing = {k for k in spec["inputs"] if k not in inputs and k != "expected_queue_revision"}
    if extra or missing:
        raise ContractError(f"inputs mismatch: extra={sorted(extra)} missing={sorted(missing)}")
    out = dict(spec["fixed"])
    for key, value in inputs.items():
        if not isinstance(value, str):
            raise ContractError(f"{key} must be a string")
        if key in ("queue_repository", "prepare_repository") and value not in PUBLIC_TARGETS:
            raise ContractError("target is not a selectable public repository")
        if key == "queue_request":
            value = _validate_request(value)
        elif key == "expected_queue_revision" and not REVISION.fullmatch(value):
            raise ContractError("expected_queue_revision must be 'none' or a revision number")
        elif key == "prepare_queue_id" and not QUEUE_ID.fullmatch(value):
            raise ContractError("invalid queue id")
        elif key in ("prepare_issues", "issue_order") and not ISSUES.fullmatch(value):
            raise ContractError(f"{key} must be comma-separated issue numbers")
        out[key] = value
    if operation != "submit" and spec["workflow"] == DELIVERY and "expected_queue_revision" not in out:
        raise ContractError("expected_queue_revision is required")
    return {"workflow": spec["workflow"], "ref": "main", "inputs": out,
            "approval_required": spec["approval"], "effect": spec["effect"]}


def gh_command(dispatch: Mapping[str, Any]) -> list[str]:
    """argv for `gh workflow run` (no shell); the UI sends the same body to the REST API."""
    argv = ["gh", "workflow", "run", dispatch["workflow"], "--ref", dispatch["ref"]]
    for key, value in dispatch["inputs"].items():
        argv += ["-f", f"{key}={value}"]
    return argv


def export() -> dict[str, Any]:
    """Language-neutral form for other clients (the private Control Center copies this)."""
    pats = {"queue_id": QUEUE_ID, "revision": REVISION, "issues": ISSUES}
    out = {"operations": OPERATIONS, "public_targets": list(PUBLIC_TARGETS),
           "patterns": {k: "^" + v.pattern.replace("\\Z", "$") for k, v in pats.items()}}
    return json.loads(json.dumps(out))  # tuples -> lists; JS has no \Z


if __name__ == "__main__":
    print(json.dumps(export(), indent=1, sort_keys=True))
