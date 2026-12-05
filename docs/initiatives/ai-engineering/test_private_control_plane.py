"""Offline tests: private targets, repository policy and privacy boundaries (#232).

Repository names are the public allowlist; every path, check and issue is synthetic.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cursor_queue as q
import cursor_queue_ops as ops
import cursor_task_prep as prep
import repository_policy as rp
from control_plane import PRIVATE_CONTROL_REPO, PUBLIC_CONTROL_REPO

PRIVATE = "DaniilSydorenko/listing-kit"
PUBLIC = "DaniilSydorenko/haversine-geolocation"
HERE = Path(__file__).resolve().parent
ENTRY = {"default_branch": "main", "required_checks": ["Gitleaks", "Unit"],
         "integration": ["owner_only"], "max_launches": 2, "max_repairs": 0,
         "denied_paths": [".github/", "yarn.lock"]}


class GH:
    def __init__(self, repository=PRIVATE, private=True, checks=("Gitleaks", "Unit")):
        self.root, self.private, self.checks, self.reads = f"/repos/{repository}", private, checks, []

    def get_json(self, path, params=None):
        self.reads.append(path)
        tail = path[len(self.root):]
        if tail == "":
            return {"default_branch": "main", "private": self.private}
        if tail == "/rules/branches/main":
            return [{"type": "required_status_checks", "parameters": {
                "required_status_checks": [{"context": c} for c in self.checks]}}]
        if tail == "/pulls":
            return []
        if tail.startswith("/issues/"):
            return {"state": "open", "title": "t", "body": ""}
        raise AssertionError(path)


def request(repository=PRIVATE, paths=("src/a.ts",), **extra):
    return {"queue_id": "pp-1", "repository": repository, "issues": [1],
            "allowed_paths": {"1": list(paths)}, **extra}


class Base(unittest.TestCase):
    def policy(self, entry=ENTRY, repository=PRIVATE, raw=None):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        self.addCleanup(os.unlink, handle.name)
        handle.write(raw if raw is not None
                     else json.dumps({"schema": 1, "repositories": {repository: entry}}))
        handle.close()
        return {rp.POLICY_ENV: handle.name}

    def plane(self, control=PRIVATE_CONTROL_REPO, **env):
        p = patch.dict(os.environ, {"GITHUB_REPOSITORY": control, **env}, clear=True)
        p.start()
        self.addCleanup(p.stop)


class VisibilityTests(Base):
    def test_private_plane_queues_a_private_target_with_a_policy(self):
        self.plane(**self.policy())
        spec = ops.build_spec(GH(), request())
        self.assertEqual(spec["repository"], PRIVATE)
        self.assertEqual(spec["tasks"][0]["required_checks"], ["Gitleaks", "Unit"])
        self.assertEqual(spec["policy"]["integration"], "owner_only")

    def test_public_plane_still_refuses_before_any_read_even_with_a_policy(self):
        self.plane(PUBLIC_CONTROL_REPO, **self.policy())
        for fn in (lambda gh: ops.build_spec(gh, request()),
                   lambda gh: prep.prepare(gh, PRIVATE, [1], queue_id="pp-1")):
            gh = GH()
            with self.assertRaisesRegex(q.QueueError, "private control plane"):
                fn(gh)
            self.assertEqual(gh.reads, [])

    def test_visibility_matrix(self):
        for control, repository, repo, refused in (
                (PUBLIC_CONTROL_REPO, PUBLIC, {"private": False}, False),
                (PUBLIC_CONTROL_REPO, PUBLIC, {"private": True}, True),  # turned private
                (PUBLIC_CONTROL_REPO, PRIVATE, {"private": True}, True),
                (PRIVATE_CONTROL_REPO, PRIVATE, {"private": True}, False),
                (PRIVATE_CONTROL_REPO, PUBLIC, {"private": True}, True),  # not a private target
                (PRIVATE_CONTROL_REPO, PRIVATE, {}, True),
                (PRIVATE_CONTROL_REPO, PRIVATE, None, True)):
            with patch.dict(os.environ, {"GITHUB_REPOSITORY": control}, clear=True):
                self.assertIs(q.visibility_refused(repository, repo), refused,
                              (control, repository, repo))


class PolicyTests(Base):
    def refused(self, reason, req=None, gh=None, **policy):
        self.plane(**self.policy(**policy))
        with self.assertRaisesRegex(q.QueueError, reason):
            ops.build_spec(gh or GH(), req or request())

    def test_private_target_without_policy_is_refused(self):
        self.plane()
        with self.assertRaisesRegex(q.QueueError, "repository_policy_missing"):
            ops.build_spec(GH(), request())
        with self.assertRaisesRegex(q.QueueError, "reviewed repository policy"):
            prep.prepare(GH(), PRIVATE, [1], queue_id="pp-1")

    def test_unreadable_or_malformed_policy_is_refused(self):
        for raw in ("{", json.dumps({"schema": 2, "repositories": {}}),
                    json.dumps({"schema": 1, "repositories": {PRIVATE: {**ENTRY, "extra": 1}}}),
                    json.dumps({"schema": 1, "repositories": {PRIVATE: {**ENTRY,
                                                                       "required_checks": []}}})):
            self.refused("repository_policy_unreadable", raw=raw)

    def test_each_limit_is_enforced(self):
        self.refused("repository_policy_integration", request(integration="low_risk_auto"))
        self.refused("repository_policy_repair_limit", request(max_repairs=1))
        self.refused("repository_policy_denied_path", request(paths=["src/a.ts", "YARN.lock"]))
        self.refused("repository_policy_denied_path", request(paths=[".github/workflows/x.yml"]))
        self.refused("repository_policy_required_checks", gh=GH(checks=("Gitleaks",)))
        self.refused("repository_policy_default_branch", entry={**ENTRY, "default_branch": "dev"})
        three = {**request(), "issues": [1, 2, 3],
                 "allowed_paths": {str(n): ["src/a.ts"] for n in (1, 2, 3)}}
        self.refused("repository_policy_launch_limit", three)

    def test_denial_rules_are_exact_files_or_directories(self):
        self.assertFalse(rp.denied(ENTRY, "src/yarn.lock.ts"))
        self.assertFalse(rp.denied(ENTRY, "docs/.github-notes.md"))


class PrivatePlaneLifecycleTests(unittest.TestCase):
    def test_lifecycle_runs_under_the_private_identity(self):
        """Module constants bind the control repository at import: needs a fresh process."""
        env = {**os.environ, "GITHUB_REPOSITORY": PRIVATE_CONTROL_REPO,
               "AI_ENG_PRIVATE_PLANE_CHILD": "1"}
        run = subprocess.run([sys.executable, "-m", "unittest", "test_private_plane_lifecycle"],
                             cwd=HERE, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr[-4000:])
        self.assertIn("Ran 2 tests", run.stderr)
        self.assertNotIn("skipped", run.stderr.splitlines()[-1])


if __name__ == "__main__":
    unittest.main()
