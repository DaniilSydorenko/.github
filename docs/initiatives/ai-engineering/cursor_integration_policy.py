"""Low-risk integration and bounded repair policy (#231). Pure, offline, INERT.

``AUTO_INTEGRATION_ACTIVE`` is False: this module only *decides*; nothing here
merges, launches or calls GitHub. The owner-only merge stays in force until the
replacement policy is reviewed and a separate change flips the switch.

Risk is classified from the files the PR ACTUALLY changes (never from issue
text), and every condition must hold; any doubt is OWNER_REQUIRED or STOP.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

AUTO_INTEGRATION_ACTIVE = False
MAX_CHANGED_FILES = 12

# Always owner: authentication/authorization, credentials, payments, migrations,
# production infrastructure, governance and release policy.
HIGH_RISK = re.compile(
    r"(^|/)\.github/|(^|/)\.cursor/|(^|/)(CODEOWNERS|AGENTS\.md|SECURITY\.md|LICENSE[^/]*|"
    r"\.releaserc[^/]*|release\.config\.[^/]*|renovate\.json5?|dependabot\.ya?ml)$|"
    r"(^|/)(package(-lock)?\.json|pnpm-lock\.yaml|yarn\.lock|Dockerfile[^/]*|docker-compose[^/]*\.ya?ml|"
    r"\.env[^/]*|[^/]*\.tf|[^/]*\.tfvars)$|"
    r"(^|/)(infra|infrastructure|deploy|deployment|terraform|k8s|helm|migrations?|db|release|releases|"
    r"secrets?|auth|authn|authz|oauth|iam|payments?|billing)(/|$)|"
    r"auth|secret|token|credential|password|payment|billing|migration|permission",
    re.IGNORECASE)
TEST_PATH = re.compile(r"(^|/)(spec|test|tests|__tests__)(/|$)|\.(spec|test)\.[A-Za-z0-9]+$|(^|/)test_[^/]*\.py$")
DOC_PATH = re.compile(r"\.(md|mdx|txt|rst)$", re.IGNORECASE)


def classify_paths(files: list[str]) -> dict[str, Any]:
    high = sorted(p for p in files if HIGH_RISK.search(p))
    cats = sorted({"test" if TEST_PATH.search(p) else "docs" if DOC_PATH.search(p) else "code"
                   for p in files})
    return {"risk": "high" if high else "low", "high_paths": high, "categories": cats}


def _inactive(control: str, expired: bool) -> str | None:
    if control != "ACTIVE":
        return "queue_" + str(control).lower()
    return "queue_authorization_expired" if expired else None


def integration_decision(*, policy: Mapping[str, Any], control_state: str, expired: bool,
                         verdict: Mapping[str, Any], allowed_paths: list[str],
                         bound_head_sha: str, branch_protection_verified: bool) -> dict[str, Any]:
    """AUTO_MERGE_ELIGIBLE | OWNER_REQUIRED | WAIT | STOP, with every reason.

    ``may_merge`` is True only if the policy is activated AND every gate holds.
    """
    def out(decision: str, *reasons: str, **extra: Any) -> dict[str, Any]:
        eligible = decision == "AUTO_MERGE_ELIGIBLE"
        return {"decision": decision, "reasons": list(reasons),
                "may_merge": eligible and AUTO_INTEGRATION_ACTIVE, **extra}

    stopped = _inactive(control_state, expired)
    if stopped:
        return out("STOP", stopped)
    if verdict.get("status") == "PENDING_CI":
        return out("WAIT", "required_ci_pending")
    if verdict.get("status") != "INTEGRATION_ELIGIBLE":
        return out("STOP", "acceptance_not_eligible:" + str(verdict.get("reason")))
    if verdict.get("exact_head") != bound_head_sha or verdict.get("ci") != "SUCCESS":
        return out("STOP", "exact_head_ci_not_verified")
    if branch_protection_verified is not True:
        return out("STOP", "branch_protection_unverified")
    files = verdict.get("files")
    if (not isinstance(files, list) or not files or len(files) > MAX_CHANGED_FILES
            or any(not isinstance(p, str) for p in files)
            or not set(files) <= set(allowed_paths)):
        return out("STOP", "scope_drift_or_inventory_invalid")
    cls = classify_paths(files)
    reasons = []
    if policy.get("integration") != "low_risk_auto":
        reasons.append("policy_owner_only")
    if cls["risk"] == "high":
        reasons.append("high_risk_paths")
    if (any(TEST_PATH.search(p) for p in allowed_paths)
            and not any(TEST_PATH.search(p) for p in files)
            and not all(DOC_PATH.search(p) for p in files)):
        reasons.append("regression_test_missing")  # semantic acceptance
    if reasons:
        return out("OWNER_REQUIRED", *reasons, classification=cls)
    return out("AUTO_MERGE_ELIGIBLE", "all_gates_passed", classification=cls)


REPAIRABLE = ("required_ci_failed", "regression_test_missing")


def repair_decision(*, policy: Mapping[str, Any], control_state: str, expired: bool,
                    failure: str, repairs_used: Any, provider_state_clear: bool) -> dict[str, Any]:
    """REPAIR (one explicitly budgeted attempt) or STOP; never a second repair."""
    def out(decision: str, reason: str) -> dict[str, Any]:
        return {"decision": decision, "reason": reason}

    stopped = _inactive(control_state, expired)
    if stopped:
        return out("STOP", stopped)
    if provider_state_clear is not True:
        return out("STOP", "ambiguous_provider_state")
    if failure not in REPAIRABLE:
        return out("STOP", "failure_not_repairable:" + failure)  # scope drift, rejection, etc.
    if type(repairs_used) is not int or repairs_used < 0:
        return out("STOP", "repair_count_unknown")
    budget = policy.get("max_repairs")
    if type(budget) is not int or not 0 <= budget <= 1 or repairs_used >= budget:
        return out("STOP", "repair_budget_exhausted")
    return out("REPAIR", "within_authorized_repair_budget")
