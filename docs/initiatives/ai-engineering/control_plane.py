"""Single reviewed control-plane constant (#232). Pure; no I/O, no credentials.

The engine runs unchanged in two deployments. The control repository is the one the
workflow is running in, accepted only if it is on this closed allowlist; anything
else (unset, a fork, an unknown name) falls back to the public HQ and therefore to
the strictest behaviour. Private targets are accepted ONLY when the control plane
is the private repository, so their metadata can never reach this public repository.
"""
from __future__ import annotations

import os
from typing import Mapping

PUBLIC_CONTROL_REPO = "DaniilSydorenko/.github"
PRIVATE_CONTROL_REPO = "DaniilSydorenko/engineering-autopilot"


def control_repo(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    running = env.get("GITHUB_REPOSITORY")
    return PRIVATE_CONTROL_REPO if running == PRIVATE_CONTROL_REPO else PUBLIC_CONTROL_REPO


def private_targets_allowed(environ: Mapping[str, str] | None = None) -> bool:
    return control_repo(environ) == PRIVATE_CONTROL_REPO
