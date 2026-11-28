"""Exact-head merge mechanism (#231). INERT: refuses unless the policy is activated.

The merge is a pure function of an injected write transport and a decision from
``cursor_integration_policy.integration_decision``. Nothing here constructs a
transport or holds a credential, and no live path calls it: activation needs a
separate owner-approved change (AUTO_INTEGRATION_ACTIVE) and a target-repository
write credential that does not exist.
"""
from __future__ import annotations

from typing import Any, Mapping

SHA = __import__("re").compile(r"[0-9a-f]{40}\Z")


def merge_exact_head(transport: Any, *, repository: str, pr_number: int, head_sha: str,
                     decision: Mapping[str, Any], allowed_paths: list[str]) -> dict[str, Any]:
    """Squash-merge ``head_sha`` only. GitHub itself rejects (409) if the head moved."""
    def stop(reason: str, **extra: Any) -> dict[str, Any]:
        return {"outcome": "STOP", "reason": reason, "merged": False, **extra}

    if decision.get("decision") != "AUTO_MERGE_ELIGIBLE" or decision.get("may_merge") is not True:
        return stop("integration_not_activated_or_not_eligible")
    if type(pr_number) is not int or pr_number <= 0 or not isinstance(head_sha, str) \
            or not SHA.fullmatch(head_sha):
        return stop("invalid_pr_or_head")
    pr = transport.get_json(f"/repos/{repository}/pulls/{pr_number}")
    if not isinstance(pr, dict) or pr.get("state") != "open" or pr.get("draft") is True:
        return stop("pr_not_open")
    if (pr.get("head") or {}).get("sha") != head_sha:
        return stop("head_moved_before_merge")
    files = transport.get_json(f"/repos/{repository}/pulls/{pr_number}/files",
                               {"per_page": "100"})
    paths = [f.get("filename") for f in files] if isinstance(files, list) else None
    if (not paths or len(paths) >= 100 or any(not isinstance(p, str) for p in paths)
            or not set(paths) <= set(allowed_paths)):
        return stop("scope_recheck_failed")
    result = transport.put_json(f"/repos/{repository}/pulls/{pr_number}/merge",
                                {"sha": head_sha, "merge_method": "squash"})
    if isinstance(result, dict) and result.get("merged") is True:
        return {"outcome": "MERGED", "merged": True, "merge_sha": result.get("sha"),
                "exact_head": head_sha}
    return stop("merge_refused_by_github", detail=str((result or {}).get("message"))[:200])
