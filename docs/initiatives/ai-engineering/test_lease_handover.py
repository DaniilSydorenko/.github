"""Offline migration and rollback safety of the single protected lease (#232)."""
from __future__ import annotations

import io
import json
import os
import contextlib
import unittest
from unittest.mock import patch

import cursor_queue as q
import lease_handover as h
from control_plane import PRIVATE_CONTROL_REPO as PRIVATE, PUBLIC_CONTROL_REPO as PUBLIC
from cursor_tasks import DEFAULT_MODEL, deactivate
from github_ref_lease import Controller, GitHubRefStore, LeaseError, RefConflict
from test_cursor_engine_e2e import GitData, sha

TARGET = "DaniilSydorenko/haversine-geolocation"


def url(n):
    return f"https://github.com/{TARGET}/issues/{n}"


class Repo(GitData):
    """GitData plus ref creation, a missing ref and tree entry deletion."""

    def __init__(self, *, absent=False):
        super().__init__()
        self.writes = 0
        if absent:
            self.head = None

    def call(self, method, path, body=None):
        if method == "GET" and path.startswith("/git/ref/heads/") and self.head is None:
            raise LeaseError(f"GitHub HTTP 404 on GET (no body exposed)")
        if method != "GET":
            self.writes += 1
        if method == "POST" and path == "/git/refs":
            if self.head is not None:
                raise RefConflict("exists")
            self.head = body["sha"]
            return {}
        if method == "POST" and path == "/git/trees":
            files = dict(self.trees[body["base_tree"]]) if "base_tree" in body else {}
            for entry in body["tree"]:
                if "sha" in entry and entry["sha"] is None:
                    del files[entry["path"]]
                    continue
                blob = sha(entry["content"])
                self.blobs[blob] = entry["content"].encode()
                files[entry["path"]] = blob
            ident = sha(sorted(files.items()))
            self.trees[ident] = files
            return {"sha": ident}
        return super().call(method, path, body)


def store(repo, name):
    s = GitHubRefStore(name, "fake")
    s._call = repo.call
    return s


class Handover(unittest.TestCase):
    def setUp(self):
        self.addCleanup(deactivate)
        self.pub_repo, self.prv_repo = Repo(), Repo(absent=True)
        self.pub, self.prv = store(self.pub_repo, PUBLIC), store(self.prv_repo, PRIVATE)
        self.run_request(self.pub, "request-public-1", 1)

    def run_request(self, s, rid, n):
        c = Controller(s)
        self.assertEqual(c.acquire(rid, url(n)), "ACQUIRED")
        c.transition(rid, "RESERVED", "DISPATCHING")
        c.transition(rid, "DISPATCHING", "RUNNING", run_id="run-" + str(n))
        c.transition(rid, "RUNNING", "VERIFYING")
        c.release_verified(rid, provider_terminal=True, integration_accepted=True,
                           manual_approval=True)

    def freeze(self, s=None, here=PUBLIC):
        s = s or self.pub
        return h.freeze(s, here=here, expected_sha=s.read().sha)

    def adopt(self, marker, source=None, destination=None, here=PRIVATE):
        return h.adopt(source or self.pub, destination or self.prv, here=here,
                       expected_marker_sha=marker)

    def move(self):
        marker = self.freeze()["marker_commit"]
        self.assertEqual(self.adopt(marker)["outcome"], "ADOPTED")
        return marker

    def queue(self, state="ACTIVE"):
        spec = {"schema": 1, "queue_id": "mig", "repository": TARGET, "default_branch": "master",
                "model": DEFAULT_MODEL, "accept_subagent_risk": False, "max_launches": 1,
                "policy": {"expires_at": "2099-01-01T00:00:00Z", "max_repairs": 0,
                           "integration": "owner_only", "continuation": "single",
                           "risk": "low_only"},
                "tasks": [{"issue": 5, "order": 1, "allowed_paths": ["src/a.ts"],
                           "required_checks": ["Gitleaks"]}]}
        doc = q.submit(self.pub, spec, workflow_run_id="1", actor="DaniilSydorenko",
                       expected_queue_revision=None)
        if state != "ACTIVE":
            doc = q.set_control(self.pub, "stop", workflow_run_id="2", actor="DaniilSydorenko",
                                expected_queue_revision=doc["revision"])
        return doc

    # -- old executor is shut out -------------------------------------------------

    def test_frozen_public_lease_refuses_every_engine_path(self):
        old = self.pub.read()
        self.freeze()
        for action in (self.pub.read,
                       lambda: Controller(self.pub).acquire("request-new-0001", url(9)),
                       lambda: q.set_control(self.pub, "resume", workflow_run_id="3",
                                             actor="DaniilSydorenko", expected_queue_revision=1)):
            with self.assertRaises(LeaseError):
                action()
        with self.assertRaises(RefConflict):  # a run holding the old snapshot loses the CAS
            self.pub.advance(old, {**old.state, "revision": old.state["revision"] + 1})

    def test_real_tick_gate_is_a_noop_on_a_frozen_lease(self):
        import cursor_delivery_cycle as cycle
        self.freeze()
        out = io.StringIO()
        with patch.dict(os.environ, {"GH_TOKEN": "x"}, clear=True), \
                patch.object(cycle, "GitHubRefStore", lambda *a: self.pub), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            cycle.main(["tick-gate"])
        result = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertEqual((result["act"], result["reason"]), (False, "queue_or_lease_unreadable"))

    # -- preconditions ------------------------------------------------------------

    def test_freeze_needs_an_idle_reviewed_lease(self):
        stale = self.pub.read().sha
        Controller(self.pub).acquire("request-held-001", url(2))
        self.assertEqual(h.freeze(self.pub, here=PUBLIC, expected_sha=stale)["reason"],
                         "lease_moved_since_review")
        writes = self.pub_repo.writes
        self.assertEqual(self.freeze()["reason"], "lease_not_idle")
        self.assertEqual(self.pub_repo.writes, writes)

    def test_freeze_refuses_an_unfinished_queue_until_stopped(self):
        doc = self.queue()
        self.assertEqual(self.freeze()["reason"], "queue_not_complete_or_stopped")
        q.set_control(self.pub, "stop", workflow_run_id="2", actor="DaniilSydorenko",
                      expected_queue_revision=doc["revision"])
        self.assertEqual(self.freeze()["outcome"], "FROZEN")

    def test_freeze_refuses_a_running_task_even_when_stopped(self):
        doc = self.queue("STOPPED")
        q.set_progress(self.pub, 5, "RUNNING", {}, expected_spec_digest=doc["spec_digest"])
        self.assertEqual(self.freeze()["reason"], "queue_task_running")

    # -- continuation -------------------------------------------------------------

    def test_replay_history_and_revision_chain_continue(self):
        before = self.pub.read().state
        self.move()
        after = self.prv.read()
        self.assertEqual(after.state["consumed_request_hashes"], before["consumed_request_hashes"])
        self.assertEqual(after.state["revision"], before["revision"] + 1)
        self.assertEqual(after.state["phase"], "IDLE")
        self.assertIsNone(q.load(self.prv, after))  # no public queue is revived
        self.assertEqual(Controller(self.prv).acquire("request-public-1", url(1)),
                         "ALREADY_CONSUMED")

    def test_pre_post_recovery_works_on_the_adopted_chain(self):
        self.move()
        c = Controller(self.prv)
        self.assertEqual(c.acquire("request-private-1", url(7)), "ACQUIRED")
        c.transition("request-private-1", "RESERVED", "IDLE")
        self.assertEqual(c.acquire("request-private-1", url(7), recover_pre_post=True),
                         "ACQUIRED")

    def test_interrupted_handover_leaves_no_writable_lease_and_can_be_rerun(self):
        marker = self.freeze()["marker_commit"]
        real = self.prv_repo.call

        def lost(method, path, body=None):
            if path == "/git/refs":
                raise LeaseError("GitHub request/response unknown; stop")
            return real(method, path, body)

        self.prv._call = lost
        with self.assertRaises(LeaseError):
            self.adopt(marker)
        self.assertEqual(h.status(self.pub)["outcome"], "FROZEN")
        self.assertIsNone(self.prv_repo.head)
        self.prv._call = real
        self.assertEqual(self.adopt(marker)["outcome"], "ADOPTED")
        self.assertEqual(self.adopt(marker)["outcome"], "ALREADY_ADOPTED")

    def test_adopt_refuses_wrong_marker_destination_or_writable_destination(self):
        live = self.pub.read().sha
        with self.assertRaisesRegex(LeaseError, "not frozen"):
            self.adopt(live)
        marker = self.freeze()["marker_commit"]
        self.assertEqual(self.adopt("0" * 40)["reason"], "source_marker_moved_or_missing")
        self.assertEqual(self.adopt(marker, here=PUBLIC)["reason"],
                         "marker_names_another_destination")
        existing = Repo()
        with self.assertRaisesRegex(LeaseError, "not frozen"):
            self.adopt(marker, destination=store(existing, PRIVATE))
        self.assertEqual(existing.writes, 0)

    def test_tampered_marker_is_refused(self):
        marker = self.freeze()["marker_commit"]
        commit = self.pub_repo.commits[marker]
        body = json.loads(commit["message"][len(h.MOVED_PREFIX):])
        commit["message"] = h.MOVED_PREFIX + json.dumps({**body, "replay_count": 0})
        with self.assertRaisesRegex(LeaseError, "does not match"):
            self.adopt(marker)
        self.assertIsNone(self.prv_repo.head)

    # -- rollback -----------------------------------------------------------------

    def test_return_before_any_private_admission(self):
        self.queue("STOPPED")
        before = self.pub.read().state
        self.move()
        back = self.freeze(self.prv, PRIVATE)["marker_commit"]
        self.assertEqual(self.adopt(back, self.prv, self.pub, PUBLIC)["outcome"], "ADOPTED")
        after = self.pub.read()
        self.assertEqual(after.state["consumed_request_hashes"], before["consumed_request_hashes"])
        self.assertGreater(after.state["revision"], before["revision"])
        self.assertIsNone(q.load(self.pub, after))
        with self.assertRaises(LeaseError):
            self.prv.read()

    def test_return_after_private_work_would_publish_ids_and_is_refused(self):
        self.move()
        self.run_request(self.prv, "request-private-1", 7)
        back = self.freeze(self.prv, PRIVATE)["marker_commit"]
        writes = self.pub_repo.writes
        self.assertEqual(self.adopt(back, self.prv, self.pub, PUBLIC)["reason"],
                         "private_request_ids_must_not_become_public")
        self.assertEqual(self.pub_repo.writes, writes)

    # -- boundaries ---------------------------------------------------------------

    def test_output_never_carries_work_urls_or_queue_content(self):
        self.queue("STOPPED")
        frozen = self.freeze()
        text = json.dumps([frozen, self.adopt(frozen["marker_commit"]), h.status(self.pub),
                           h.status(self.prv)])
        for secret in (TARGET, "github.com", "src/a.ts", "request-public-1", "mig"):
            self.assertNotIn(secret, text)

    def test_writes_require_the_owner_workflow(self):
        out = io.StringIO()
        with patch.dict(os.environ, {"AI_ENG_LEASE_WRITER_TOKEN": "x"}, clear=True), \
                patch.object(h, "GitHubRefStore", side_effect=AssertionError("no store")), \
                contextlib.redirect_stdout(out):
            code = h.main(["freeze", "--expected-lease-sha", "0" * 40])
        self.assertEqual(code, 3)
        self.assertIn("handover_workflow_context_missing_or_untrusted", out.getvalue())


if __name__ == "__main__":
    unittest.main()
