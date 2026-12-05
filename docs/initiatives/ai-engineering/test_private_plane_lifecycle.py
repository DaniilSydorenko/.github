"""Real tick lifecycle for a private target in the private control plane (#232).

Runs only in the child process started by test_private_control_plane (offline fakes).
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import patch

import cursor_batch_tick as bt
import cursor_delivery_cycle as cycle
import cursor_protected_dispatch as protected
import cursor_queue as q
import cursor_queue_ops as ops
import repository_policy as rp
import test_cursor_engine_e2e as e2e
from control_plane import PRIVATE_CONTROL_REPO

CHILD = os.environ.get("AI_ENG_PRIVATE_PLANE_CHILD") == "1"
PRIVATE = "DaniilSydorenko/listing-kit"


class PrivateTarget(e2e.Target):
    def get_json(self, path, params=None):
        out = super().get_json(path, params)
        if path == f"/repos/{PRIVATE}":
            return {**out, "private": True}
        return out

    def owner_merges(self, issue):
        pr = next(p for p in self.prs.values() if p["issue"] == issue)
        self.main = e2e.sha("merge", pr["number"])
        pr.update(state="closed", merged=True, merged_by={"login": "DaniilSydorenko"},
                  merge_commit_sha=self.main)


@unittest.skipUnless(CHILD, "needs the private control-plane process")
class PrivatePlaneLifecycle(e2e.Engine):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        self.addCleanup(os.unlink, handle.name)
        json.dump({"schema": 1, "repositories": {PRIVATE: {
            "default_branch": "master", "required_checks": list(e2e.CHECKS),
            "integration": ["owner_only"], "max_launches": 3, "max_repairs": 0,
            "denied_paths": [".github/"]}}}, handle)
        handle.close()
        self.policy = handle.name
        env = {**e2e.ENV, "GITHUB_REPOSITORY": PRIVATE_CONTROL_REPO,
               "GITHUB_WORKFLOW_REF":
                   f"{PRIVATE_CONTROL_REPO}/{bt.TICK_WORKFLOW}@refs/heads/main",
               rp.POLICY_ENV: handle.name}
        env.pop("AI_ENG_TARGET_MERGE_ACTOR")  # the private plane holds no merge credential
        for item in (patch.object(e2e, "REPO", PRIVATE), patch.object(e2e, "ENV", env),
                     patch.object(e2e, "Target", PrivateTarget)):
            item.start()
            self.addCleanup(item.stop)
        super().setUp()
        # No merge transport is patched in: the real function must find no credential.
        no_token = patch.object(cycle, "_merge_transport", lambda gh: None)
        no_token.start()
        self.addCleanup(no_token.stop)

    def submit(self):
        spec = ops.build_spec(self.target, {
            "queue_id": "private-e2e", "repository": PRIVATE, "issues": list(e2e.ISSUES),
            "allowed_paths": {str(n): [e2e.PATHS[n]] for n in e2e.ISSUES},
            "continuation": "sequential", "approval": "batch", "ttl_hours": 24})
        q.submit(self.store, spec, workflow_run_id="1", actor="DaniilSydorenko",
                 expected_queue_revision=None)

    def test_owner_merges_each_task_and_the_batch_continues(self):
        self.assertEqual(protected.LEASE_REPO, PRIVATE_CONTROL_REPO)
        self.assertEqual(self.store.api, "https://api.github.com/repos/" + PRIVATE_CONTROL_REPO)
        for done, issue in enumerate(e2e.ISSUES, start=1):
            out = self.tick()
            self.assertEqual(self.states()[done - 1], "RUNNING", out)
            self.assertEqual(self.cursor.posts, list(e2e.ISSUES[:done]))
            out = self.tick()  # waiting for the owner: nothing merged, nothing new
            self.assertEqual((self.phase(), len(self.cursor.posts)), ("VERIFYING", done), out)
            self.target.owner_merges(issue)
            if done < len(e2e.ISSUES):
                continue  # the next tick releases and dispatches the following task
            self.tick()
        self.assert_complete()

    def test_tightened_policy_stops_the_next_dispatch(self):
        with open(self.policy, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "repositories": {}}, fh)
        out = self.tick()
        self.assertEqual(out["reason"], "repository_policy_missing", out)
        self.assertEqual((self.cursor.posts, self.phase()), ([], "IDLE"))


if __name__ == "__main__":
    unittest.main()
