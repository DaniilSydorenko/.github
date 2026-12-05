"""Per-repository policy for a control plane (#232). Policy only: no secrets, no I/O
beyond reading the one file the workflow names.

The file lives in the control repository that runs the engine, so the rules of a
private target never appear here. It can only narrow what a queue may do: it grants
nothing and is never authority to launch or merge. A configured but unreadable or
malformed file is STOP, and a private target without an entry is STOP.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Mapping

POLICY_ENV = "AI_ENG_REPOSITORY_POLICY"
KEYS = {"default_branch", "required_checks", "integration", "max_launches", "max_repairs",
        "denied_paths"}
INTEGRATIONS = ("owner_only", "low_risk_auto")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")


class PolicyError(ValueError):
    """Unreadable or malformed policy: nothing may be queued or launched."""


def _strings(value: Any, *, allow_empty: bool) -> bool:
    return (isinstance(value, list) and (allow_empty or bool(value))
            and all(isinstance(x, str) and x for x in value) and len(set(value)) == len(value))


def load(environ: Mapping[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """Repository -> entry; {} only when no policy file is configured."""
    path = (os.environ if environ is None else environ).get(POLICY_ENV)
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        raise PolicyError("repository policy file unreadable") from None
    if (not isinstance(doc, dict) or set(doc) != {"schema", "repositories"} or doc["schema"] != 1
            or not isinstance(doc["repositories"], dict)):
        raise PolicyError("repository policy shape invalid")
    for name, e in doc["repositories"].items():
        if (not REPOSITORY.fullmatch(name) or not isinstance(e, dict) or set(e) != KEYS
                or not isinstance(e["default_branch"], str) or not e["default_branch"]
                or not _strings(e["required_checks"], allow_empty=False)
                or not _strings(e["integration"], allow_empty=False)
                or not set(e["integration"]) <= set(INTEGRATIONS)
                or type(e["max_launches"]) is not int or e["max_launches"] < 1
                or type(e["max_repairs"]) is not int or not 0 <= e["max_repairs"] <= 1
                or not _strings(e["denied_paths"], allow_empty=True)):
            raise PolicyError("repository policy entry invalid")
    return doc["repositories"]


def denied(entry: Mapping[str, Any], path: str) -> bool:
    """A rule ending in "/" denies the directory; otherwise the exact file."""
    low = path.lower()
    return any(low.startswith(r.lower()) if r.endswith("/") else low == r.lower()
               for r in entry["denied_paths"])


def violation(spec: Mapping[str, Any], *, required: bool,
              environ: Mapping[str, str] | None = None) -> str | None:
    """Why this queue spec breaks its repository's policy, or None.

    ``required`` (private targets) makes a missing entry a violation.
    """
    try:
        entry = load(environ).get(spec["repository"])
    except PolicyError:
        return "repository_policy_unreadable"
    if entry is None:
        return "repository_policy_missing" if required else None
    pol = spec["policy"]
    if spec["default_branch"] != entry["default_branch"]:
        return "repository_policy_default_branch"
    if pol["integration"] not in entry["integration"]:
        return "repository_policy_integration"
    if spec["max_launches"] > entry["max_launches"]:
        return "repository_policy_launch_limit"
    if pol["max_repairs"] > entry["max_repairs"]:
        return "repository_policy_repair_limit"
    for task in spec["tasks"]:
        if not set(entry["required_checks"]) <= set(task["required_checks"]):
            # The branch rules no longer require what the policy demands.
            return "repository_policy_required_checks"
        if any(denied(entry, p) for p in task["allowed_paths"]):
            return "repository_policy_denied_path"
    return None
