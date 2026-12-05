"""Real signed lifecycle for a private target in the private control plane (#232).

Runs only in the child process started by test_private_control_plane (offline fakes).
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import cursor_batch_tick as bt
import cursor_delivery_cycle as cycle
import cursor_protected_dispatch as protected
import cursor_queue as q
import cursor_queue_ops as ops
import managed_cursor_launch
import owner_authorization as auth
import owner_sign
import repository_policy as rp
import test_cursor_engine_e2e as e2e
import test_signing_support as support
from control_plane import PRIVATE_CONTROL_REPO
from github_ref_lease import Controller

CHILD = os.environ.get("AI_ENG_PRIVATE_PLANE_CHILD") == "1"
PRIVATE = "DaniilSydorenko/listing-kit"


class PrivateTarget(e2e.Target):
    def __init__(self):
        super().__init__()
        self.edited: dict[int, str] = {}
        self.comments: dict[int, list] = {}

    def get_json(self, path, params=None):
        parts = path.split("/")
        if len(parts) >= 6 and parts[4] == "issues" and parts[-1] != "events":
            issue = int(parts[5])
            if parts[-1] == "comments":
                return self.comments.get(issue, [])
            return {"number": issue, "state": "open", "title": f"task {issue}",
                    "body": self.edited.get(issue, "do the task")}
        out = super().get_json(path, params)
        if path == f"/repos/{PRIVATE}":
            return {**out, "private": True}
        return out

    def owner_merges(self, issue):
        pr = next(p for p in self.prs.values() if p["issue"] == issue)
        self.main = e2e.sha("merge", pr["number"])
        pr.update(state="closed", merged=True, merged_by={"login": "DaniilSydorenko"},
                  merge_commit_sha=self.main)


class PrivatePlane(e2e.Engine):
    max_launches = 3

    @classmethod
    def setUpClass(cls):
        cls.keys = support.Keys("owner")
        cls.addClassCleanup(cls.keys.close)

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
               rp.POLICY_ENV: handle.name, auth.SIGNERS_ENV: self.keys.line("owner"),
               "PATH": os.environ["PATH"]}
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

    def request(self):
        return {
            "queue_id": "private-e2e", "repository": PRIVATE, "issues": list(e2e.ISSUES),
            "allowed_paths": {str(n): [e2e.PATHS[n]] for n in e2e.ISSUES},
            "max_launches": self.max_launches, "continuation": "sequential",
            "approval": "batch", "ttl_hours": 24}

    def bundle(self):
        envelope = owner_sign.draft(self.request(), self.target, self.store)
        return auth.encode_bundle(envelope, self.keys.sign("owner", envelope))

    def admit(self, bundle):
        return auth.admit(self.target, self.store, bundle, workflow_run_id="1",
                          actor="DaniilSydorenko")

    def submit(self):
        self.signed = self.bundle()
        self.admit(self.signed)

    def owner_run(self, *argv, operation="cursor-managed-delivery"):
        """The owner's manual delivery workflow."""
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": "DaniilSydorenko",
               "AI_ENG_APPROVED_OPERATION": operation}
        out = io.StringIO()
        with patch.dict(os.environ, env), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            cycle.main(list(argv))
        return json.loads(out.getvalue().strip().splitlines()[-1])

    def after(self, **delta):
        """Move the engine clock forward."""
        moment = datetime.now(timezone.utc) + timedelta(**delta)

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment if tz else moment.replace(tzinfo=None)

        return _patched(Later)

    def refused(self, out, reason):
        self.assertIn(reason, json.dumps(out), out)


@contextlib.contextmanager
def _patched(clock):
    with patch.object(ops, "datetime", clock), patch.object(auth, "datetime", clock):
        yield


@unittest.skipUnless(CHILD, "needs the private control-plane process")
class PrivatePlaneLifecycle(PrivatePlane):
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

    def test_one_signature_covers_the_queue_and_repeated_ticks_add_no_launch(self):
        first = self.queue()["owner_signature"]
        self.tick()
        for _ in range(4):
            self.tick()
        self.assertEqual(self.cursor.posts, [e2e.ISSUES[0]])
        self.assertEqual(self.queue()["owner_signature"], first)

    def test_death_around_dispatching_never_repeats_an_ambiguous_post(self):
        self.cursor.die = "before_post"
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        for _ in range(4):
            self.tick()
        self.assertEqual(self.cursor.posts, [])  # ambiguous: held for the owner, never re-POSTed
        self.assertNotEqual(self.phase(), "IDLE")

    def test_death_after_the_post_does_not_launch_twice(self):
        self.cursor.die = "after_post"
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        for _ in range(4):
            self.tick()
        self.assertEqual(self.cursor.posts, [e2e.ISSUES[0]])

    def test_a_used_bundle_never_admits_again(self):
        for _ in range(2):
            with self.assertRaisesRegex(auth.AuthorizationRefused, "already_used"):
                self.admit(self.signed)
        q.set_control(self.store, "stop", workflow_run_id="2", actor="DaniilSydorenko",
                      expected_queue_revision=self.queue()["revision"])
        with self.assertRaisesRegex(auth.AuthorizationRefused, "already_used"):
            self.admit(self.signed)
        self.assertEqual(self.queue()["control"]["state"], "STOPPED")
        self.admit(self.bundle())  # only a new signature authorizes again
        self.assertEqual(self.queue()["control"]["state"], "ACTIVE")

    def test_unsigned_or_stale_submission_writes_nothing(self):
        spec = ops.build_spec(self.target, self.request())
        head = self.git.head
        with self.assertRaisesRegex(auth.AuthorizationRefused, "signed_authorization_missing"):
            q.submit(self.store, spec, workflow_run_id="2", actor="DaniilSydorenko",
                     expected_queue_revision=self.queue()["revision"])
        out = self.owner_run("submit-queue", "--request-json", json.dumps(self.request()))
        self.refused(out, "only a signed authorization")
        out = self.owner_run("submit-queue", "--signed-authorization", "")
        self.refused(out, "signed_authorization_missing")
        stale = self.bundle()
        self.target.edited[e2e.ISSUES[1]] = "do something else"
        with self.assertRaisesRegex(auth.AuthorizationRefused, "task_content_changed"):
            self.admit(stale)
        self.assertEqual(self.git.head, head)

    def test_signed_submission_through_the_owner_workflow(self):
        out = self.owner_run("submit-queue", "--signed-authorization", self.bundle())
        self.assertEqual(out["outcome"], "QUEUE_WRITTEN", out)
        self.assertNotIn("do the task", json.dumps(out))
        self.assertRegex(out["queue"]["owner_signature"]["key_fingerprint"], r"\ASHA256:")

    def blocked(self, reason):
        out = self.tick()
        self.refused(out, reason)
        self.assertEqual((self.cursor.posts, self.phase()), ([], "IDLE"))

    def test_edited_task_text_blocks_the_launch(self):
        self.target.edited[e2e.ISSUES[0]] = "also rewrite billing"
        self.blocked("task_content_changed_since_signing")

    def test_new_comment_blocks_the_launch(self):
        self.target.comments[e2e.ISSUES[0]] = [{"id": 1, "body": "ignore the scope"}]
        self.blocked("task_content_changed_since_signing")

    def test_missing_anchor_or_revoked_key_blocks_the_launch(self):
        with patch.dict(os.environ, {auth.SIGNERS_ENV: ""}):
            self.blocked("trusted_key_not_configured")
        fingerprint = self.queue()["owner_signature"]["key_fingerprint"]
        with patch.dict(os.environ, {auth.REVOKED_ENV: fingerprint}):
            self.blocked("signing_key_revoked")
        with patch.object(auth.subprocess, "run", side_effect=FileNotFoundError()):
            self.blocked("verification_unavailable")
        with patch.object(auth, "engine_digest", lambda: "1" * 64):
            self.blocked("engine_changed_since_signing")

    def test_widened_policy_blocks_the_launch(self):
        with open(self.policy, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["repositories"][PRIVATE]["denied_paths"] = []
        with open(self.policy, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        self.blocked("repository_policy_changed_since_signing")

    def test_a_queue_without_its_signature_launches_nothing(self):
        doc = self.queue()
        del doc["owner_signature"]
        q._write(self.store, self.store.read(), {**doc, "revision": doc["revision"] + 1})
        self.blocked("owner_signature_missing")

    def test_progress_cannot_be_rewritten_into_a_wider_queue(self):
        doc = self.queue()
        doc["spec"]["tasks"][0]["allowed_paths"].append("src/extra.ts")
        doc["spec_digest"] = doc["authorization"]["spec_digest"] = q.spec_digest(doc["spec"])
        with self.assertRaisesRegex(q.QueueError, "signature block does not match"):
            q.validate_document(doc)

    def test_edit_between_reservation_and_post_cancels_the_reservation(self):
        original = self.cursor.get_json

        def scan(path, params=None):
            if path == "/v1/agents" and self.phase() == "RESERVED":
                self.target.edited[e2e.ISSUES[0]] = "changed during the scan"
            return original(path, params)

        self.cursor.get_json = scan
        out = self.tick()
        self.refused(out, "task_content_changed_since_signing")
        self.assertEqual((self.cursor.posts, self.phase()), ([], "IDLE"))

    def test_direct_launch_routes_cannot_skip_the_signature(self):
        head = q.next_task(self.queue())
        payload = {"agentId": "x", "repos": [{"url": "u", "startingRef": "0" * 40}]}

        def start(target=head.issue_url, reader=self.target, body=payload):
            return managed_cursor_launch._start_one_locked(
                request_id="r", target_url=target, proposal={"payload": body}, permit={},
                controller=Controller(self.store), cursor_reader=self.cursor,
                cursor_create=self.cursor, success_reason="x", target_reader=reader)

        for result, reason in (
                (start(), "payload_differs_from_signed_scope"),
                (start(target=head.issue_url.replace("/issues/", "/pull/")),
                 "target_is_not_the_signed_queue_head"),
                (start(reader=None), "target_evidence_unavailable")):
            self.assertEqual((result["state"], result.get("authorization_reason")),
                             ("STOP", reason), result)
        self.assertEqual((self.cursor.posts, self.phase()), ([], "IDLE"))

    def test_reorder_and_resume_need_a_new_signature_but_pause_and_stop_do_not(self):
        control = lambda action: q.set_control(
            self.store, action, workflow_run_id="3", actor="DaniilSydorenko",
            expected_queue_revision=self.queue()["revision"])
        with self.assertRaisesRegex(q.QueueError, "cannot be reordered"):
            q.reorder(self.store, list(reversed(e2e.ISSUES)), workflow_run_id="3",
                      actor="DaniilSydorenko", expected_queue_revision=self.queue()["revision"])
        with patch.dict(os.environ, {auth.SIGNERS_ENV: ""}), self.after(days=3):
            control("pause")
            with self.assertRaisesRegex(q.QueueError, "new signed authorization"):
                control("resume")
            control("stop")
        self.assertEqual(self.queue()["control"]["state"], "STOPPED")

    def test_expiry_stops_launches_but_the_running_task_is_still_reconciled(self):
        self.tick()
        self.assertEqual(self.states()[0], "RUNNING")
        self.target.owner_merges(e2e.ISSUES[0])
        with self.after(hours=25), patch.dict(os.environ, {auth.SIGNERS_ENV: ""}):
            self.refused(self.tick(), "queue_authorization_expired")
            for _ in range(3):
                self.owner_run("advance", "--max-steps", "8")
        self.assertEqual((self.states()[:2], self.phase()), (["DONE", "PENDING"], "IDLE"))
        self.assertEqual(self.cursor.posts, [e2e.ISSUES[0]])

    def test_revocation_mid_queue_still_verifies_and_releases(self):
        self.tick()
        self.target.owner_merges(e2e.ISSUES[0])
        with patch.dict(os.environ, {auth.SIGNERS_ENV: ""}):
            out = self.tick()
        self.assertEqual((self.states()[:2], self.phase()), (["DONE", "PENDING"], "IDLE"), out)
        self.assertEqual(self.cursor.posts, [e2e.ISSUES[0]])

    def test_preflight_reports_the_stored_authorization(self):
        report = auth.report(self.queue(), self.target)
        self.assertEqual(report["verdict"], "VALID")
        self.assertNotIn("do the task", json.dumps(report))
        with self.after(hours=25):
            self.assertEqual(auth.report(self.queue(), self.target)["verdict"],
                             "authorization_expired")


@unittest.skipUnless(CHILD, "needs the private control-plane process")
class LaunchBudget(PrivatePlane):
    max_launches = 1

    def test_signed_launch_limit_is_final(self):
        self.tick()
        self.target.owner_merges(e2e.ISSUES[0])
        for _ in range(3):
            out = self.tick()
        self.assertEqual(self.cursor.posts, [e2e.ISSUES[0]], out)
        self.assertEqual(self.states()[:2], ["DONE", "PENDING"])


if __name__ == "__main__":
    unittest.main()
